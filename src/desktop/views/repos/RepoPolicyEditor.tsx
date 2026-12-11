import type { PluginContext } from '@hermes/plugin-sdk'
import type { ChangeEvent, FormEvent, KeyboardEvent } from 'react'
import { patchRepo } from '../../api/repos'
import type { RepoPatchValue } from '../../api/repos'
import { usePendingLocks } from '../../api/locks'
import { host, useQueryClient, useState } from '../../api/runtime'
import { parseV2Error, v2Key } from '../../api/v2'
import { plural } from '../../pure/formatters'
import type { PolicyFieldV2, RepoV2 } from '../../types/api.generated'
import { POLICY_FIELDS, fmtPolicyValue, servedPolicyFields } from './policyFields'
import type { PolicyFieldSpec, PolicyKey } from './policyFields'

/** Field -> the user's selection, only for fields the user changed; `''` means Inherit (clearable fields). */
export type RepoEdits = Partial<Record<PolicyKey, string>>

/**
 * The select value the live snapshot implies: the stored override (valid or not), else `''` (Inherit) for a
 * clearable field or the effective value for a mandatory one (`''` only when nothing is served).
 */
export function liveChoice(spec: PolicyFieldSpec, field: PolicyFieldV2): string {
  if ((field.source === 'repo' || field.source === 'invalid') && field.value !== null) return String(field.value)
  return spec.clearable === true || field.effective === null ? '' : String(field.effective)
}

/** `v` as a number only when it is a decimal integer JS represents exactly (never a rounded neighbour), else null. */
function exactInt(v: string): number | null {
  if (!/^\d+$/.test(v) || BigInt(v) > BigInt(Number.MAX_SAFE_INTEGER)) return null
  return Number(v)
}

/**
 * Why each edit cannot be saved: a mandatory field left empty, or a numeric field that is not a whole number
 * from 1 to Number.MAX_SAFE_INTEGER. Save refuses while any is listed, so a dirty edit is never silently dropped.
 */
export function editErrors(edits: RepoEdits): string[] {
  const errors: string[] = []
  for (const f of POLICY_FIELDS) {
    const v = edits[f.key]
    if (v === undefined) continue
    if (f.numeric === true && !/^[1-9]\d*$/.test(v)) errors.push(`${f.label} must be a positive integer.`)
    else if (f.numeric === true && exactInt(v) === null) errors.push(`${f.label} must be ${Number.MAX_SAFE_INTEGER} or less.`)
    else if (v === '' && f.clearable !== true) errors.push(`${f.label} is required.`)
  }
  return errors
}

/** The PATCH body of `edits`: Inherit is `null` (clearable fields only), a numeric field an exact whole number, anything else as typed. */
export function editsBody(edits: RepoEdits): Record<string, RepoPatchValue> {
  const body: Record<string, RepoPatchValue> = {}
  for (const f of POLICY_FIELDS) {
    const v = edits[f.key]
    if (v === undefined) continue
    body[f.key] = v === '' && f.clearable === true ? null : f.numeric === true ? exactInt(v) ?? v : v
  }
  return body
}

/** Choosing the live value again drops the edit, so the field follows later refreshes again. */
export function applyEdit(edits: RepoEdits, key: PolicyKey, value: string, live: string): RepoEdits {
  const next: RepoEdits = { ...edits }
  if (value === live) delete next[key]
  else next[key] = value
  return next
}

function FieldControl({ slug, spec, field, value, dirty, onChange }: { slug: string; spec: PolicyFieldSpec; field: PolicyFieldV2; value: string; dirty: boolean; onChange: (v: string) => void }) {
  // Several repository editors can be open at once, so ids carry the slug (as the card heading id does).
  const id = `fc2-pe-${slug}-${spec.key}`
  const extra = value !== '' && !spec.options.includes(value) ? [value] : []
  return <div className="fc2-field" data-field={spec.key} data-dirty={dirty ? 'true' : 'false'}>
    <label key="l" className="fc2-label" htmlFor={id}>
      {spec.label}
      {dirty ? <span key="c" className="fc2-changed">{' · changed'}</span> : null}
    </label>
    {spec.numeric === true
      ? <input key="s" id={id} name={spec.key} className="fc2-in" type="number" min={1} step={1} inputMode="numeric" value={value} onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(String(e.target.value))} />
      : <select key="s" id={id} name={spec.key} className="fc2-in" value={value} onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange(String(e.target.value))}>
        {spec.clearable === true
          ? <option key="__inherit" value="">{`Inherit (global: ${fmtPolicyValue(field.inherited)})`}</option>
          : value === '' ? <option key="__unset" value="" disabled>{'—'}</option> : null}
        {[...spec.options, ...extra].map(o => <option key={o} value={o}>{o}</option>)}
      </select>}
    {field.source === 'invalid' ? <span key="w" className="fc2-err">{`Invalid value · using ${fmtPolicyValue(field.effective)}`}</span> : null}
  </div>
}

function GuardBar({ count, onKeep, onDiscard }: { count: number; onKeep: () => void; onDiscard: () => void }) {
  return <div className="fc2-savebar" role="alertdialog" aria-label="Discard changes?" data-guard="true">
    <span key="t" className="fc2-savebar-t">{`Discard ${plural(count, 'unsaved change', 'unsaved changes')}?`}</span>
    <button key="k" type="button" className="fc2-btn fc2-btn--sm" data-action="keep-editing" onClick={onKeep}>{'Keep editing'}</button>
    <button key="d" type="button" className="fc2-btn fc2-btn--sm" data-action="discard" onClick={onDiscard}>{'Discard'}</button>
  </div>
}

function SaveBar({ count, saving, onClose }: { count: number; saving: boolean; onClose: () => void }) {
  return <div className="fc2-savebar">
    <span key="t" className="fc2-savebar-t" aria-live="polite">{count > 0 ? plural(count, 'unsaved change', 'unsaved changes') : 'No changes yet'}</span>
    <button key="c" type="button" className="fc2-btn fc2-btn--sm" data-action="close-editor" disabled={saving} onClick={onClose}>{count > 0 ? 'Cancel' : 'Close'}</button>
    <button key="s" type="submit" className="fc2-btn fc2-btn--sm fc2-btn--pri" data-action="save-policy" disabled={saving || count === 0} aria-busy={saving ? 'true' : 'false'}>
      {saving ? 'Saving…' : 'Save policy'}
    </button>
  </div>
}

/** One `FieldControl` per served policy field: the user's edit, else the live choice; an edit hides the guard. */
function fieldControls(repo: RepoV2, edits: RepoEdits, setEdits: (update: (prev: RepoEdits) => RepoEdits) => void, setGuard: (open: boolean) => void) {
  return servedPolicyFields(repo).map(([spec, field]) => {
    const live = liveChoice(spec, field)
    const value = edits[spec.key] ?? live
    return <FieldControl key={spec.key} slug={repo.slug} spec={spec} field={field} value={value} dirty={spec.key in edits} onChange={v => {
      setEdits(prev => applyEdit(prev, spec.key, v, live))
      setGuard(false)
    }} />
  })
}

/** A form keydown handler that consumes Escape (default and propagation) and runs `close`. */
function closeOnEscape(close: () => void): (e: KeyboardEvent<HTMLFormElement>) => void {
  return (e: KeyboardEvent<HTMLFormElement>) => {
    if (e.key !== 'Escape') return
    e.preventDefault()
    e.stopPropagation()
    close()
  }
}

/**
 * Per-repository policy editor. Untouched fields always show the live (possibly refreshed) snapshot; edited
 * fields keep the user's choice across background refreshes. Save PATCHes only the edited fields.
 */
export function RepoPolicyEditor({ ctx, repo, name, onClose }: { ctx: PluginContext; repo: RepoV2; name: string; onClose: () => void }) {
  const client = useQueryClient()
  const [edits, setEdits] = useState<RepoEdits>({})
  const [guard, setGuard] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const locks = usePendingLocks(ctx, 'repo-policy')
  const saving = locks.has(repo.slug)
  const count = Object.keys(edits).length
  const close = () => {
    if (saving) return
    if (count > 0) setGuard(true)
    else onClose()
  }
  const save = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    if (count === 0) return
    const invalid = editErrors(edits)
    if (invalid.length > 0) {
      setError(invalid.join(' '))
      return
    }
    if (!locks.claim(repo.slug)) return
    setError(null)
    try {
      await patchRepo(ctx, repo.slug, editsBody(edits))
    } catch (err) {
      setError(parseV2Error(err).message)
      return
    } finally {
      locks.release(repo.slug)
    }
    client.invalidateQueries({ queryKey: v2Key('repos') }).catch(() => undefined)
    host.notify({ kind: 'success', message: `Saved policy for ${name}` })
    setEdits({})
    onClose()
  }
  const onKeyDown = closeOnEscape(close)
  return <form className="fc2-drawer fc2-editor" data-editor={repo.slug} aria-label={`Edit policy for ${name}`} aria-busy={saving ? 'true' : 'false'} noValidate onSubmit={e => { void save(e) }} onKeyDown={onKeyDown}>
    <fieldset key="f" className="fc2-form-grid" disabled={saving}>
      {fieldControls(repo, edits, setEdits, setGuard)}
    </fieldset>
    {error === null ? null : <p key="e" className="fc2-err" role="alert">{error}</p>}
    {guard && count > 0
      ? <GuardBar key="bar" count={count} onKeep={() => setGuard(false)} onDiscard={() => { setEdits({}); setGuard(false); onClose() }} />
      : <SaveBar key="bar" count={count} saving={saving} onClose={close} />}
  </form>
}
