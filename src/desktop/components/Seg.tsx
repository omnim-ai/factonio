import { Glyph } from './Glyph'

export interface SegOption {
  readonly value: string
  readonly label: string
  /** A served count shown after the label (never computed by the client). */
  readonly count?: number | null
  /** The count is a needs-you count: above zero it carries the diamond and is named "N need you". */
  readonly need?: boolean
  readonly disabled?: boolean
}

function Count({ o }: { o: SegOption }) {
  if (typeof o.count !== 'number') return null
  const need = o.need === true && o.count > 0
  return <span className="fc2-seg-n" data-need={need ? 'true' : undefined}>
    {need ? <Glyph key="g" kind="dia" /> : null}
    {String(o.count)}
  </span>
}

const nameOf = (o: SegOption) => (o.need === true && typeof o.count === 'number' ? `${o.label}, ${o.count} need you` : undefined)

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
