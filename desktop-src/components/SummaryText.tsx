/** A plain-English `{headline, detail}` inside a `.fc-sb-callout-body`: bold headline, neutral detail. */
export function SummaryText({ headline, detail }: { headline: string; detail: string }) {
  return [
    <span key="h" className="fc-sb-co-head">{headline}</span>,
    ' ',
    <span key="d" className="fc-sb-co-detail">{detail}</span>
  ]
}
