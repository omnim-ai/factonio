// A Queued Unit's served reason sentence. A `stack_parent` reason links just its served reference (`#568`, `!73`), in
// place, to the parent's PR or MR. Anything but a usable served link (absent, unsafe or not in the sentence) is plain text.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { MouseEvent } from 'react'
import { openExternalUrl } from '../api/host'
import { safeHttpsUrl } from '../pure/formatters'
import type { QueueReasonV2 } from '../types/api.generated'

interface ParentLink { readonly before: string; readonly ref: string; readonly after: string; readonly url: string }

/** The sentence split around its served parent reference; null without a usable link (an older backend serves no parent). */
export function parentLink(reason: QueueReasonV2): ParentLink | null {
  const parent = (reason as { parent?: { ref?: unknown; url?: unknown } | null }).parent
  const url = safeHttpsUrl(parent?.url)
  const ref = parent?.ref
  if (url === null || typeof ref !== 'string' || !/^[#!]\d+$/.test(ref)) return null
  const [before, after, more] = reason.sentence.split(ref)
  return before === undefined || after === undefined || more !== undefined || /^\d/.test(after) ? null : { before, ref, after, url }
}

/** The sentence, with the parent reference as an external link. The link never activates a row around it. */
export function ReasonSentence({ ctx, reason }: { ctx: PluginContext; reason: QueueReasonV2 }) {
  const link = parentLink(reason)
  if (link === null) return <>{reason.sentence}</>
  const go = (e: MouseEvent) => {
    e.preventDefault()
    e.stopPropagation()
    openExternalUrl(ctx, link.url)
  }
  return <>
    {link.before}
    <a key="p" className="fc2-link fc2-parent-ref" data-action="open-parent" href={link.url} rel="noopener noreferrer" onClick={go}>{link.ref}</a>
    {link.after}
  </>
}
