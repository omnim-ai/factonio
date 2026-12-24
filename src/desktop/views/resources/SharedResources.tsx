import type { PluginContext } from '@hermes/plugin-sdk'
import { useStatusQuery } from '../../api/live'
import { useResourceEditor } from '../../api/resourceEditor'
import type { PolicyHealth, ResourceEditor } from '../../api/resourceEditor'
import { useResourceFeed } from '../../api/resources'
import { useEffect } from '../../api/runtime'
import { hasCapability } from '../../api/v2'
import { PoolForm } from './PoolForm'
import { PoolConflict, PoolReview } from './PoolReview'
import { FirstRead, PoolPairs, RetryButton, StaleWarning, Unsupported, Warning, singleClick, useFocusKeys } from './parts'
import type { RegisterRef } from './parts'

const UNSUPPORTED = 'This server does not support Shared Resources. Update Factonio to see and change host pools.'

interface BodyProps { readonly editor: ResourceEditor; readonly register: RegisterRef; readonly onRetry: () => void }

/** The open draft: why it cannot be confirmed now, the last refusal, then its review or its fields. */
function Draft({ editor, register, onRetry }: BodyProps) {
  const { block, failure, review } = editor
  const saving = editor.pending === 'saving'
  return <div className="fc2-res-edit">
    {failure === null ? null : <Warning key="failure" state="failure">{failure}</Warning>}
    {block === null ? null : <Warning key="block" state="blocked" action={block.retry ? <RetryButton key="r" register={register} onRetry={onRetry} /> : undefined}>
        {`${block.text} Draft kept. Review and confirmation are unavailable.`}
      </Warning>}
    {editor.changed && !saving ? <PoolConflict key="conflict" editor={editor} register={register} /> : null}
    {review !== null && (saving || editor.ready)
      ? <PoolReview key="review" editor={editor} pools={review.pools} register={register} />
      : <PoolForm key="form" editor={editor} register={register} />}
  </div>
}

/** Why this viewer has no Edit control, or null. */
function readOnlyReason(editor: ResourceEditor, writable: boolean): string | null {
  if (!writable) return 'Read only · This server cannot change host pools from here. Update Factonio to edit them.'
  return editor.mayEdit ? null : 'Read only · Only eligible owners can change pools.'
}

function Configured({ editor, register, onRetry, writable, policy }: BodyProps & { writable: boolean; policy: PolicyHealth }) {
  if (editor.feed.reading === null) return <FirstRead feed={editor.feed} unsupported={UNSUPPORTED} register={register} onRetry={onRetry} />
  const reason = readOnlyReason(editor, writable)
  return <div className="fc2-res-edit">
    <StaleWarning key="stale" feed={editor.feed} register={register} onRetry={onRetry} />
    {policy === 'failed' && reason === null && editor.feed.error === null
      ? <Warning key="policy" state="blocked" action={<RetryButton key="r" register={register} onRetry={onRetry} />}>{'Could not refresh factory policy. Editing is unavailable until it loads.'}</Warning>
      : null}
    {reason === null ? null : <p key="ro" className="fc2-res-line" data-state="read-only">{reason}</p>}
    <PoolPairs key="pairs" pools={editor.current} label="Host pools" />
  </div>
}

/**
 * Settings → Shared Resources: the host's pool limits and, for an eligible owner, their reviewed replacement. It stays
 * mounted beside the policy content whatever that read does; `policy` is that read's health and `onRetryPolicy` its refetch.
 */
export function SharedResources({ ctx, policy, onRetryPolicy }: { ctx: PluginContext; policy: PolicyHealth; onRetryPolicy: () => void }) {
  const { status } = useStatusQuery(ctx)
  const supported = hasCapability(status.data, 'v2_resources')
  const writable = supported && hasCapability(status.data, 'v2_resources_write')
  const feed = useResourceFeed(ctx, supported)
  const editor = useResourceEditor(ctx)
  useEffect(() => { editor.guard(writable, policy) }, [editor, writable, policy])
  useEffect(() => {
    editor.takeFocus() // asked for while no view was mounted (a save that ended elsewhere): focus has moved on
    return () => editor.leave()
  }, [editor])
  const { register, within } = useFocusKeys(() => editor.takeFocus(), ['retry', 'keep', 'check', 'edit', 'title'])
  const retry = () => {
    if (policy !== 'ok') onRetryPolicy()
    feed.refresh()
  }
  const editing = editor.rows !== null
  const blocked = editor.block !== null
  return <section className="fc2-res fc2-res--edit" aria-labelledby="fc2-res-edit-h" data-section="fc2-res-edit-h" {...within}>
    <div key="bar" className="fc2-res-bar">
      <h3 key="h" id="fc2-res-edit-h" className="fc2-res-h" ref={register('title')} tabIndex={-1}>{'Shared Resources'}</h3>
      {editing || !supported || !editor.mayEdit ? null : <button key="e" type="button" ref={register('edit')} className="fc2-btn" data-action="edit-pools" aria-disabled={blocked ? 'true' : undefined} onClick={singleClick(() => editor.open())}>{'Edit pools'}</button>}
    </div>
    <p key="scope" className="fc2-res-line">{'These limits apply to all repositories and profiles on this host.'}</p>
    <p key="notice" className="fc2-res-line fc2-res-notice" role="status">{editor.notice || (supported ? feed.announce : '')}</p>
    {editing ? <Draft key="draft" editor={editor} register={register} onRetry={retry} />
      : supported ? <Configured key="body" editor={editor} register={register} onRetry={retry} writable={writable} policy={policy} />
        : <Unsupported key="body">{UNSUPPORTED}</Unsupported>}
  </section>
}
