import type { PluginContext } from '@hermes/plugin-sdk'
import type { KeyboardEvent, MouseEvent, ReactElement } from 'react'
import { replyInChat } from '../../api/host'
import type { sidebarTrail } from '../../api/queries'
import { CardRowDuration } from '../../components/CardTimer'
import { Icon } from '../../components/Icons'
import { PrLink } from '../../components/PrLink'
import { SummaryText } from '../../components/SummaryText'
import { barrierStr, domSafe, mentionsHoldout, needsInput } from '../../pure/barrier'
import { PHASE_LABEL } from '../../pure/constants'
import { settledCallouts } from '../../pure/countersign'
import { cardChangeUrl } from '../../pure/forge'
import { shortSha, verdictTone } from '../../pure/formatters'
import type { computeWorkstreamArenas, computeWorkstreamPanels, workstreamMode } from '../../pure/panels'
import type { publishEligibility } from '../../pure/publish'
import { calloutKindLabel, stageOfPhase, verdictLabel } from '../../pure/sidebar'
import { cardDisplayTitle, enhanceCardCallouts } from '../../pure/summaries'
import { verifyCardModelBadge } from '../../pure/vendor'
import type { SummaryCallout } from '../../pure/summaries'
import type { designApprovalState } from '../../pure/trail'
import { cardArenaTag, cardAttn, cardCallouts, cardTitle, isAttention, isUnresolvedInconclusive, isUnresolvedReject } from '../../pure/workstreams'
import type { Card, EligiblePublish } from '../../types/domain'
import { CardDrawer } from './CardDrawer'
import { DesignApproval } from './DesignApproval'

type RowPublish = ReturnType<typeof publishEligibility>

/** A card's attention flags, derived once per render. */
interface CardFlags {
  rej: boolean
  inc: boolean
  attn: boolean
  ask: boolean
}

export interface CardRowProps {
  ctx: PluginContext
  card: Card
  wsCards: Card[]
  open: boolean
  onToggle: () => void
  /** The card's decisions source; null when no workstream-scoped trail exists (the drawer omits Decisions). */
  trail: ReturnType<typeof sidebarTrail> | null
  panel: ReturnType<typeof computeWorkstreamPanels>[number] | null
  mode: ReturnType<typeof workstreamMode>
  arena: ReturnType<typeof computeWorkstreamArenas>[number] | null
  publish: RowPublish | null
  design: ReturnType<typeof designApprovalState>
  human: boolean
  round: number
  calmRunning?: boolean
  hidePhaseTag?: boolean
  titleOverride?: string | null
  hidePrLink?: boolean
  /** An owner countersign covers the card: no red alarm, its findings kept as a calm `muted` callout. */
  settled?: boolean
  onPublish: ((card: Card, publish: EligiblePublish) => void) | null
  onReport: (() => void) | null
  /** The `/cards` snapshot anchor (ms) a running card's timers tick from; null freezes them. */
  cardAnchorMs?: number | null
}

const SETTLED: CardFlags = { rej: false, inc: false, attn: false, ask: false }

function cardFlags(c: Card, wsCards: Card[], settled: boolean): CardFlags {
  if (settled) return { ...SETTLED, ask: needsInput(c) }
  const rej = isUnresolvedReject(c, wsCards)
  const inc = !rej && isUnresolvedInconclusive(c, wsCards)
  return { rej, inc, attn: isAttention(c, wsCards), ask: needsInput(c) }
}

function cardDotStatus(c: Card, f: CardFlags) {
  return f.ask ? 'needs_input' : f.rej ? 'reject' : f.inc ? 'inconclusive' : c.status
}

function cardStatusWord(c: Card, f: CardFlags) {
  return f.ask ? 'needs input' : f.rej ? 'rejected' : f.inc ? 'inconclusive' : c.status
}

// Spotlight rows drop the phase pill; a row with no model chip or verdict keeps a quiet phase label so its dot never sits alone.
const vendorBadge = (c: Card) => {
  const stage = stageOfPhase(c.phase)
  return verifyCardModelBadge(c, stage === 'code' || stage === 'behavior')
}

function cardPhaseTag(c: Card, hidePhaseTag: boolean) {
  const label = PHASE_LABEL[String(c.phase)] || barrierStr(c.phase) || 'other'
  if (!hidePhaseTag) return <span className="fc-sb-tag" data-phase={barrierStr(c.phase) || undefined}>{label}</span>
  return vendorBadge(c) || c.arena_id || c.verdict ? null : <span className="fc-sb-spot-ph">{label}</span>
}

function cardVendorTag(c: Card) {
  const arenaTag = cardArenaTag(c)
  if (arenaTag) {
    return <span className="fc-sb-vendor fc-sb-arena-tag" data-arena-role={c.arena_role} title={arenaTag.title}>
      {arenaTag.text}
    </span>
  }
  const badge = vendorBadge(c)
  if (!badge) return null
  return badge.kind === 'panel'
      ? <span className="fc-sb-vendor" data-panel-vendor={badge.vendor ?? undefined} data-panel-model={badge.model ?? undefined} title={badge.title}>{badge.label}</span>
      : <span className="fc-sb-vendor" data-verify-model={badge.label} title={badge.title}>{badge.label}</span>
}

// A settled (countersigned) card's historical verdict wears the neutral default tag.
function cardVerdictTag(c: Card, settled: boolean) {
  const tone = settled ? null : verdictTone(c.verdict)
  const verdict = c.verdict ? barrierStr(String(c.verdict)) : null
  return verdict ? <span className="fc-sb-tag" data-tone={tone || undefined} data-verdict={verdict}>{verdictLabel(verdict)}</span> : null
}

function cardTop(c: Card, f: CardFlags, { open, round, calmRunning, hidePhaseTag, anchorMs, settled }: { open: boolean; round: number; calmRunning: boolean; hidePhaseTag: boolean; anchorMs: number | null; settled: boolean }, toggle: ReactElement | null) {
  const rework = stageOfPhase(c.phase) === 'build' && Number(c.runs) > 1
  const dotStatus = cardDotStatus(c, f)
  return <div className="fc-sb-card-top">
    <span className="fc-sb-dot" data-status={dotStatus} data-calm={calmRunning && dotStatus === 'running' ? 'true' : undefined} role="img" aria-label={`Status: ${cardStatusWord(c, f)}`} />
    {cardPhaseTag(c, hidePhaseTag)}
    {cardVendorTag(c)}
    {cardVerdictTag(c, settled)}
    {round > 0 ? <span className="fc-sb-tag fc-sb-fixtag" data-tone="warn" title={`Retry ${round}`}>{`Retry ${round}`}</span> : null}
    {rework && !open ? <span className="fc-sb-tag" data-tone="warn" title="Retried after a crash, timeout or rejection">{`${c.runs} runs`}</span> : null}
    <CardRowDuration card={c} anchorMs={anchorMs} />
    {toggle}
  </div>
}

function cardPublishButton(c: Card, publish: RowPublish | null, onPublish: CardRowProps['onPublish']) {
  return publish?.eligible && onPublish
      ? <button key="pub" type="button" className="fc-sb-btn fc-sb-btn--primary fc-sb-pub" data-action="publish-change" aria-haspopup="dialog" title={`Publish ${publish.target?.branch} at ${shortSha(publish.target?.head_sha)}`} onClick={(e: MouseEvent) => {
            e?.stopPropagation?.()
            onPublish(c, publish)
          }}>
        <Icon key="i" name="up" size={11} />
        {'Publish'}
      </button>
      : null
}

function cardPublishNote(publish: RowPublish | null, onPublish: CardRowProps['onPublish']) {
  return publish?.eligible && onPublish
      ? <span key="pubnote" className="fc-sb-pub-note">
        {publish.verification?.mode === 'panel' ? 'panel passed' : 'both checks passed'}
      </span>
      : null
}

function cardPrLink(ctx: PluginContext, c: Card) {
  const pr = c.pr && !mentionsHoldout(c.pr) && !mentionsHoldout(c.change) ? c.pr : null
  if (!pr) return null
  const repoName = pr.repo ? String(pr.repo).split('/').pop() : ''
  const label = `${repoName}#${pr.number ?? ''}`
  return <PrLink ctx={ctx} pr={{ url: cardChangeUrl(c) }} className="fc-sb-pr" title={`Open ${pr.repo}#${pr.number}`} plain={label}>
    {label}
    <Icon key="ext" name="ext" size={10} />
  </PrLink>
}

/** `Reply in chat` for a needs_input card: prefills (never sends) a reply in the chat composer. */
export function replyButton(ctx: PluginContext, c: Card) {
  return <button key="reply" type="button" className="fc-sb-btn fc-sb-btn--warn" data-action="reply-in-chat" title="Prefill a reply in the chat composer (you review and send it)" onClick={(e: MouseEvent) => {
        e?.stopPropagation?.()
        return replyInChat(ctx, c)
      }}>
    <Icon key="i" name="reply" size={11} />
    {'Reply in chat'}
  </button>
}

function cardToggle(open: boolean, title: string, drawerId: string, onToggle: () => void) {
  return <button key="toggle" type="button" className="fc-sb-iconbtn" data-action="toggle-card" aria-expanded={open ? 'true' : 'false'} aria-controls={drawerId} aria-label={`${open ? 'Hide' : 'Show'} details for ${title}`} onClick={(e: MouseEvent) => {
        e?.stopPropagation?.()
        onToggle()
      }}>
    <Icon name="chev" className="fc-sb-chev" />
  </button>
}

// The footer's actions (Publish, PR link, Reply in chat); none renders no footer at all.
function cardFootActions(p: CardRowProps, ask: boolean) {
  const { ctx, card: c, publish, onPublish } = p
  const pr = p.hidePrLink ? null : cardPrLink(ctx, c)
  return [cardPublishButton(c, publish, onPublish), cardPublishNote(publish, onPublish), pr, ask ? replyButton(ctx, c) : null].filter(Boolean)
}

// With no Publish, PR link or Reply in chat there is no footer: the chevron ends the top row instead.
function cardFootParts(p: CardRowProps, ask: boolean, toggle: ReactElement) {
  const actions = cardFootActions(p, ask)
  return actions.length
    ? { foot: <div key="foot" className="fc-sb-card-foot">{[...actions, toggle]}</div>, inlineToggle: null }
    : { foot: null, inlineToggle: toggle }
}

// Substantive cards prefer their human-readable name; Verify cards keep the deterministic label.
const rowTitle = (c: Card, override: string | null) => cardDisplayTitle(c) || override || cardTitle(c)

/** A rendered callout: a card's (`SummaryCallout`) or a framing one (with an arena tooltip `title`). */
type CalloutView = Pick<SummaryCallout, 'kind' | 'headline' | 'detail'> & { tone?: string | undefined; text?: string | null; title?: string | null }

// A plain-English callout keeps the raw text in its tooltip (and in the drawer's Raw details); `acts` follow the body.
export function cardCallout(co: CalloutView, key: string, acts: ReactElement | null = null) {
  return <div key={key} className="fc-sb-callout" data-tone={co.tone} data-kind={co.kind} data-summary={co.headline ? 'true' : undefined} role="note">
    <Icon name={co.tone === 'warn' ? 'queued' : 'attention'} />
    <span className="fc-sb-callout-body" title={co.title || (co.headline ? co.text : null) || undefined}>
      <span className="fc-sb-kind">{calloutKindLabel(co.kind)}</span>
      {co.headline && co.detail ? <SummaryText headline={co.headline} detail={co.detail} /> : co.text}
    </span>
    {acts}
  </div>
}

function rowCallouts(c: Card, wsCards: Card[], settled: boolean) {
  const callouts = cardCallouts(c, wsCards)
  return enhanceCardCallouts(c, settled ? settledCallouts(c, callouts) : callouts, wsCards)
}

export function CardRow(props: CardRowProps) {
  const { ctx, card: c, wsCards, open, onToggle, trail, panel, mode, arena, publish, design, human, round, calmRunning = false, hidePhaseTag = false, titleOverride = null, onReport, cardAnchorMs = null } = props
  const settled = !!props.settled
  const f = cardFlags(c, wsCards, settled)
  const drawerId = `fc-sb-card-${domSafe(c.id)}`
  const title = rowTitle(c, titleOverride)
  const { foot, inlineToggle } = cardFootParts(props, f.ask, cardToggle(open, title, drawerId, onToggle))
  return <article className="fc-sb-card" data-id={c.id} data-open={String(open)} data-attn={cardAttn(c, f.attn, f.rej)} data-human={human ? 'true' : undefined} data-round={round ? String(round) : undefined}
    // Escape inside an open card closes its drawer.
    onKeyDown={(e: KeyboardEvent) => {
      if (e?.key === 'Escape' && open) {
        e.stopPropagation?.()
        onToggle()
      }
    }}
    // Mouse convenience: click anywhere outside the drawer/footer toggles; the
    // chevron button is the keyboard-accessible toggle.
    onClick={() => {
      const sel = globalThis.getSelection?.()
      if (sel && String(sel.toString?.() || '')) return
      onToggle()
    }}>
    {[
      cardTop(c, f, { open, round, calmRunning, hidePhaseTag, anchorMs: cardAnchorMs, settled }, inlineToggle),
      <h4 className="fc-sb-card-title" title={barrierStr(c.title) || title}>{title}</h4>,
      ...rowCallouts(c, wsCards, settled).map((co, i) => cardCallout(co, `co-${i}`)),
      design ? <DesignApproval key={`design:${c.id}`} ctx={ctx} card={c} state={design} /> : null,
      open ? <CardDrawer key="drawer" ctx={ctx} card={c} id={drawerId} trail={trail} panel={panel} mode={mode} arena={arena} publish={publish} onReport={onReport} cardAnchorMs={cardAnchorMs} /> : null,
      foot
    ]}
  </article>
}
