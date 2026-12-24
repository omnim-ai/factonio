import type { MouseEvent } from 'react'
import { poolChanges } from '../../api/resourceEditor'
import type { ResourceEditor } from '../../api/resourceEditor'
import type { ResourceLimitV2 } from '../../types/api.generated'
import { PoolPairs, Warning, slots } from './parts'
import type { RegisterRef } from './parts'

const removedBy = (before: readonly ResourceLimitV2[], after: readonly ResourceLimitV2[]): ResourceLimitV2[] =>
  before.filter(p => !after.some(a => a.name === p.name))

/** The previewed replacement: every pool that will remain, every pool it removes, and the only control that saves. Confirm
 * can appear under the pointer that just pressed Review, so a click that continues a double-click (`detail` 2 or more)
 * never saves; a keyboard activation has `detail` 0. */
export function PoolReview({ editor, pools, register }: { editor: ResourceEditor; pools: readonly ResourceLimitV2[]; register: RegisterRef }) {
  const removed = removedBy(editor.base.pools, pools)
  const saving = editor.pending === 'saving'
  return <div className="fc2-res-edit" role="group" aria-labelledby="fc2-res-review-h" data-state="review">
    <h4 key="h" id="fc2-res-review-h" className="fc2-res-h" ref={register('review')} tabIndex={-1}>{'Replace all host pools?'}</h4>
    <p key="p" className="fc2-res-line">{pools.length === 0 ? 'This will clear all pools on this host.' : 'Only the pools below will remain on this host.'}</p>
    <PoolPairs key="pairs" pools={pools} label="Proposed pools" />
    {removed.length === 0 ? null : <div key="gone" className="fc2-res-warn" data-state="removed">
        <div className="fc2-res-warn-b">
          <strong key="l" id="fc2-res-gone-h">{'Remove:'}</strong>
          <ul key="u" aria-labelledby="fc2-res-gone-h">{removed.map(p => <li key={p.name} data-pool={p.name}><code>{p.name}</code>{` (${slots(p.capacity)})`}</li>)}</ul>
        </div>
      </div>}
    <div key="acts" className="fc2-act-row">
      <button key="b" type="button" className="fc2-btn" data-action="back-to-edit" disabled={saving} onClick={() => editor.back()}>{'Back to edit'}</button>
      <button key="c" type="button" className="fc2-btn" data-action="cancel-pools" disabled={saving} onClick={() => editor.cancel()}>{'Cancel'}</button>
      <button key="s" type="button" className="fc2-btn fc2-btn--pri" data-action="confirm-pools" aria-disabled={saving ? 'true' : undefined} onClick={(e: MouseEvent) => { if (e.detail <= 1) void editor.confirm() }}>{saving ? 'Saving…' : 'Confirm'}</button>
    </div>
  </div>
}

const changeText = (from: number | null, to: number | null): string => {
  if (from === null) return `added (${slots(to ?? 0)})`
  return to === null ? `removed (was ${slots(from)})` : `${from} → ${slots(to)}`
}

/** The host list moved under the draft: what changed, the whole latest list, and the explicit way to go on. */
export function PoolConflict({ editor, register }: { editor: ResourceEditor; register: RegisterRef }) {
  const latest = editor.feed.reading?.data.resources ?? []
  return <Warning state="conflict" label="Host pools changed.">
    {'Your draft is unchanged. To keep a pool of the latest list, add it to the draft; a pool left out is removed.'}
    <ul key="diff" aria-label="Changes on the host">
      {poolChanges(editor.base.pools, latest).map(c => <li key={c.name} data-pool={c.name}><code>{c.name}</code>{` ${changeText(c.from, c.to)}`}</li>)}
    </ul>
    <PoolPairs key="latest" pools={latest} label="Latest host pools" />
    <div key="acts" className="fc2-act-row">
      <button type="button" ref={register('keep')} className="fc2-btn" data-action="keep-draft" disabled={editor.block !== null} onClick={() => editor.keepAgainstLatest()}>{'Keep draft against latest list'}</button>
    </div>
  </Warning>
}
