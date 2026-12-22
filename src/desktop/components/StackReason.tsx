// A served `stack_parent` Queued reason (display only): the served sentence with its served parent reference as a link
// that hands the served Change URL to the host; never parses a number, builds copy or reconstructs a missing link.
import type { QueueReasonV2, StackParentV2 } from '../types/api.generated'

/** A reason's served stack parent; null for another kind, an older backend, a payload outside the contract or a
 * reference its sentence does not contain (the plain sentence then shows). */
export function parentOf(reason: QueueReasonV2): StackParentV2 | null {
  const raw = (reason as { parent?: unknown }).parent
  if (reason.kind !== 'stack_parent' || typeof raw !== 'object' || raw === null) return null
  const p = raw as Partial<StackParentV2>
  return typeof p.ref === 'string' && p.ref !== '' && typeof p.url === 'string' && p.url !== '' && reason.sentence.includes(p.ref)
    ? raw as StackParentV2 : null
}

/** The served parent Unit key a surface resolves in its own collection (null: none served or no stack parent). */
export const parentUnitKey = (reason: QueueReasonV2): string | null => {
  const key = parentOf(reason)?.unit_key
  return typeof key === 'string' && key !== '' ? key : null
}

/** One served collection indexed by key (the first unit served under a key wins), built once per collection and shared by its rows. */
export function byUnitKey<U extends { readonly key: string }>(units: readonly U[]): ReadonlyMap<string, U> {
  const index = new Map<string, U>()
  for (const u of units) if (!index.has(u.key)) index.set(u.key, u)
  return index
}

/** The served sentence; a stack parent's reference in it is a button opening the parent Change. */
export function ReasonSentence({ reason, onOpenChange }: { reason: QueueReasonV2; onOpenChange: (url: string) => void }) {
  const parent = parentOf(reason)
  if (parent === null) return <>{reason.sentence}</>
  const at = reason.sentence.indexOf(parent.ref)
  return <>
    {reason.sentence.slice(0, at)}
    <button key="c" type="button" className="fc2-link fc2-reason-change" data-action="open-parent-change" onClick={() => onOpenChange(parent.url)}>{parent.ref}</button>
    {reason.sentence.slice(at + parent.ref.length)}
  </>
}
