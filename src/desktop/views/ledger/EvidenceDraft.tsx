// `Draft from session` in the anchored `Add evidence` composer: the read-only `POST /v2/trail/evidence-draft`
// request, its status and sources lines, the provenance of drafted rows and the `Couldn't verify` list. Every
// word here labels a served field; which rows ground, and whether they close the finding, are server decisions.
import type { MouseEvent } from 'react'
import { host, useEffect, useRef, useState } from '../../api/runtime'
import { parseV2Error } from '../../api/v2'
import { Glyph } from '../../components/Glyph'
import { plural } from '../../pure/formatters'
import type { DraftSourceV2, EvidenceDraftResponse, UnverifiedClaimV2 } from '../../types/api.generated'
import type { DraftApplied, Provenance } from './draft'

/** What the Ledger hands an `Add evidence` composer when the gateway advertises `v2_evidence_draft`. */
export interface DraftFeature {
  /** `evidence_draft.model_configured` of `GET /v2/trail`. */
  readonly modelConfigured: boolean
  request(decisionId: string): Promise<EvidenceDraftResponse>
}

export type DraftState =
  | { readonly phase: 'idle' }
  | { readonly phase: 'loading' }
  | { readonly phase: 'done'; readonly res: EvidenceDraftResponse }
  | { readonly phase: 'error'; readonly message: string }

const BUSY = 'Another draft is in progress. Try again in a few seconds.'
const MALFORMED = 'Factonio answered without a usable draft; add rows yourself or try again.'
const STATUSES: readonly string[] = ['drafted', 'partial', 'nothing_found']

/** The served answer when it has the documented shape, else null (fail closed: nothing is applied). */
function served(res: unknown): EvidenceDraftResponse | null {
  const r = res as Partial<EvidenceDraftResponse> | null
  if (!r || !STATUSES.includes(String(r.status)) || !Array.isArray(r.draft?.evidence)) return null
  if (!Array.isArray(r.unverified) || !Array.isArray(r.sources) || r.model === undefined) return null
  return r as EvidenceDraftResponse
}

/**
 * The draft request of one composer: single-flight; `cancel` (Save starting) drops the request in flight, and a late
 * answer after the composer closed or after `cancel` is dropped, so it never touches the form.
 */
export function useEvidenceDraft(feature: DraftFeature | null, decisionId: string | null, onDrafted: (res: EvidenceDraftResponse) => void) {
  const [state, setState] = useState<DraftState>({ phase: 'idle' })
  const liveRef = useRef(true)
  // The current request's token; 0 while none is in flight. A callback whose token is no longer current is dropped.
  const tokenRef = useRef(0)
  const seqRef = useRef(0)
  useEffect(() => {
    liveRef.current = true
    return () => { liveRef.current = false }
  }, [])
  const run = () => {
    if (feature === null || decisionId === null || tokenRef.current !== 0) return
    const token = ++seqRef.current
    tokenRef.current = token
    const current = () => liveRef.current && tokenRef.current === token
    setState({ phase: 'loading' })
    Promise.resolve().then(() => feature.request(decisionId)).then(raw => {
      if (!current()) return
      tokenRef.current = 0
      const res = served(raw)
      if (res === null) { setState({ phase: 'error', message: MALFORMED }); return }
      setState({ phase: 'done', res })
      onDrafted(res)
    }, (err: unknown) => {
      if (!current()) return
      tokenRef.current = 0
      const e = parseV2Error(err)
      setState({ phase: 'error', message: e.status === 429 ? BUSY : e.message })
    })
  }
  const cancel = () => {
    if (tokenRef.current === 0) return
    tokenRef.current = 0
    setState({ phase: 'idle' })
  }
  return { state, run, cancel }
}

/** Factonio: Evidence lives in Agent settings, beside the other auxiliary model slots. */
const EVIDENCE_MODEL_ROUTE = '/settings?tab=config:model&aux=factonio_evidence'

function openEvidenceModel(e: MouseEvent<HTMLAnchorElement>) {
  e.preventDefault?.()
  host.navigate(EVIDENCE_MODEL_ROUTE)
}

function StripHelp({ modelConfigured }: { modelConfigured: boolean }) {
  if (modelConfigured) return <p className="fc2-help">{"Proposes evidence rows from this row's Trail, card and session for you to check."}</p>
  return <p className="fc2-help">
    {'No evidence model is set, so a draft uses the Trail and the card only. Choose '}
    <b key="b">{'Factonio: Evidence'}</b>
    {' in '}
    <a key="a" className="fc2-nav-link" href={EVIDENCE_MODEL_ROUTE} data-action="open-evidence-model" onClick={openEvidenceModel}>{'Agent settings ↗'}</a>
    {' to include the session.'}
  </p>
}

const CHECK = 'Check each one before you add the correction.'

/** Proposed keys the owner's rows already held: their values were kept, nothing was replaced. */
const keptText = (applied: DraftApplied | null) => (applied === null || applied.kept.length === 0 ? '' : ` Kept your ${applied.kept.join(', ')}.`)

function statusText(res: EvidenceDraftResponse, last: DraftApplied | null) {
  // A response without rows applied nothing: what an earlier draft applied is not its outcome.
  const applied = res.draft.evidence.length === 0 ? null : last
  if (res.status === 'nothing_found') return ['Nothing to propose: no pull request, commit or proof was found for this row. Add a row yourself if you have one.']
  const kept = keptText(applied)
  if (res.status === 'partial') return [`Partial draft: only records already on file were used.${kept} ${CHECK}`]
  const rows = plural(applied?.added ?? res.draft.evidence.length, 'row', 'rows')
  if (res.model === null) return [`Drafted ${rows} from records already on file.${kept} ${CHECK}`]
  return [`Drafted ${rows} with `, <code key="m" className="fc2-mono">{res.model.model_short}</code>, `.${kept} ${CHECK}`]
}

const SOURCE_LABELS: Readonly<Record<string, string>> = { trail: 'Trail', card: 'Card', session: 'Session' }

function Source({ source }: { source: DraftSourceV2 }) {
  const label = SOURCE_LABELS[source.kind] ?? source.kind
  if (source.available) {
    return <span data-source={source.kind}>
      <span key="g" className="fc2-tone" data-tone="ok"><Glyph kind="dot" label="Available" /></span>
      {label}
    </span>
  }
  return <span data-source={source.kind}>
    <span key="g" className="fc2-tone" data-tone="muted"><Glyph kind="dash" label="Unavailable" /></span>
    {source.reason ? `${label}: ${source.reason}` : label}
  </span>
}

/** The status line (`role="status"`), then one entry per served source; a failed request says why instead. */
function DraftOutcome({ state, applied }: { state: DraftState; applied: DraftApplied | null }) {
  if (state.phase === 'idle') return null
  if (state.phase === 'loading') return <p className="fc2-led-draft-status" role="status">{'Reading the Trail, card and session…'}</p>
  if (state.phase === 'error') return <p className="fc2-err" role="alert" data-draft-error="true">{state.message}</p>
  const sources = state.res.status === 'nothing_found' ? [] : state.res.sources
  return [
    // One span: the status line is a flex row, and the model name must not stand apart from its sentence.
    <p key="s" className="fc2-led-draft-status" role="status"><span>{statusText(state.res, applied)}</span></p>,
    sources.length === 0 ? null : <p key="src" className="fc2-led-sources">{sources.map(s => <Source key={s.kind} source={s} />)}</p>,
  ]
}

/** `Draft from session`, its help sentence, then the outcome of the last request. */
export function DraftStrip({ feature, state, applied, disabled, onDraft }: { feature: DraftFeature; state: DraftState; applied: DraftApplied | null; disabled: boolean; onDraft: () => void }) {
  const loading = state.phase === 'loading'
  return [
    <div key="d" className="fc2-led-draft">
      <button key="b" type="button" className="fc2-btn fc2-btn--sm" data-action="draft-evidence" disabled={loading || disabled} aria-busy={loading ? 'true' : 'false'} onClick={onDraft}>
        {loading ? <Glyph key="g" kind="running" label="Drafting" /> : null}
        {'Draft from session'}
      </button>
      <StripHelp key="h" modelConfigured={feature.modelConfigured} />
    </div>,
    <DraftOutcome key="o" state={state} applied={applied} />,
  ]
}

/** Under a drafted evidence row: where it came from and how sure the drafter is, and whether the owner edited it. */
export function ProvenanceLine({ prov, edited }: { prov: Provenance; edited: boolean }) {
  return <p className="fc2-led-prov" data-edited={edited ? 'true' : undefined}>
    <span key="h" className="fc2-led-prov-h">{edited ? 'Drafted, edited by you' : 'Drafted'}</span>
    <span key="s" className="fc2-chip" data-chip="source">{prov.source}</span>
    <code key="r" className="fc2-mono">{prov.ref}</code>
    <q key="q">{prov.quote}</q>
    <span key="c" className="fc2-chip" data-chip="confidence">{`${prov.confidence} confidence`}</span>
  </p>
}

/** Claims the drafter could not ground: listed, never added as evidence rows. */
export function Unverified({ claims }: { claims: readonly UnverifiedClaimV2[] }) {
  if (claims.length === 0) return null
  return <div className="fc2-led-unv-group" role="group" aria-labelledby="fc2-led-unv-h">
    <h4 key="h" id="fc2-led-unv-h" className="fc2-label">{"Couldn't verify"}</h4>
    <ul key="l" className="fc2-led-unv">
      {claims.map((c, i) => <li key={`u-${i}`}>
        {c.claim}
        <span key="r" className="fc2-led-unv-reason">{` — ${c.reason}`}</span>
      </li>)}
    </ul>
    <p key="n" className="fc2-help">{'Not added. Add a row yourself if you can confirm it.'}</p>
  </div>
}
