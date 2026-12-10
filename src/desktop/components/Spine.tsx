import type { UnitSummaryV2 } from '../types/api.generated'
import { Glyph } from './Glyph'
import type { GlyphKind } from './Glyph'

type StageState = UnitSummaryV2['spine'][number]

const STATE_VIEW: Readonly<Record<StageState, { glyph: GlyphKind; tone: string; word: string }>> = {
  pending: { glyph: 'ring', tone: 'muted', word: 'waiting' },
  running: { glyph: 'spin', tone: 'info', word: 'running' },
  pass: { glyph: 'dot', tone: 'ok', word: 'passed' },
  fail: { glyph: 'x', tone: 'bad', word: 'failed' },
  warn: { glyph: 'dia', tone: 'warn', word: 'needs attention' },
  skipped: { glyph: 'dash', tone: 'muted', word: 'skipped' },
}

/** The words of one served stage state (`pass` → `passed`); unknown states read as waiting. */
export const stageStateWord = (state: StageState): string => (STATE_VIEW[state] ?? STATE_VIEW.pending).word

/** One served state as its tone-coloured shape glyph; decorative unless `label` names it. */
export function StateGlyph({ state, label }: { state: StageState; label?: string | undefined }) {
  const v = STATE_VIEW[state] ?? STATE_VIEW.pending
  return <span className="fc2-spine-step" data-tone={v.tone} data-state={state}>
    <Glyph kind={v.glyph} label={label} />
  </span>
}

/**
 * The micro-spine: one glyph per served stage state, oldest first. `labels` are the served stage labels
 * (taxonomy `stages`); the whole spine is one image named "<label> <state>, …".
 */
export function Spine({ states, labels }: { states: readonly StageState[]; labels: readonly string[] }) {
  const views = states.map(s => STATE_VIEW[s] ?? STATE_VIEW.pending)
  const name = views.map((v, i) => `${labels[i] ?? `Stage ${i + 1}`} ${v.word}`).join(', ')
  return <span className="fc2-spine" role="img" aria-label={name}>
    {states.map((s, i) => <StateGlyph key={String(i)} state={s} />)}
  </span>
}
