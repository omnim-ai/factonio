import { Glyph } from './Glyph'

export interface SegOption {
  readonly value: string
  readonly label: string
  /** A served count shown after the label (never computed by the client). */
  readonly count?: number | null
  /** The count is a needs-you count: above zero it carries the diamond and is named "N need you"; zero prints nothing. */
  readonly need?: boolean
  readonly disabled?: boolean
}

/** A needs-you count of zero prints no number and no diamond. */
const shownCount = (o: SegOption): number | null => (typeof o.count !== 'number' || (o.need === true && o.count <= 0) ? null : o.count)

function Count({ o }: { o: SegOption }) {
  const n = shownCount(o)
  if (n === null) return null
  const need = o.need === true
  return <span className="fc2-seg-n" data-need={need ? 'true' : undefined}>
    {need ? <Glyph key="g" kind="dia" /> : null}
    {String(n)}
  </span>
}

const nameOf = (o: SegOption) => {
  const n = shownCount(o)
  return o.need === true && n !== null ? `${o.label}, ${n} need you` : undefined
}

/** Segmented control: one pressed button per option, 24px targets. */
export function Seg({ label, options, value, onChange }: { label: string; options: readonly SegOption[]; value: string; onChange: (value: string) => void }) {
  return <div className="fc2-seg" role="group" aria-label={label}>
    {options.map(o => <button key={o.value} type="button" className="fc2-seg-btn" data-value={o.value} aria-pressed={o.value === value ? 'true' : 'false'}
      aria-label={nameOf(o)} disabled={o.disabled === true} onClick={() => onChange(o.value)}>
      {o.label}
      <Count key="n" o={o} />
    </button>)}
  </div>
}
