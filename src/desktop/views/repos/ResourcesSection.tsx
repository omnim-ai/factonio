import type { PluginContext } from '@hermes/plugin-sdk'
import type { FormEvent, ReactNode } from 'react'
import { useLastGood } from '../../api/live'
import { usePendingLocks } from '../../api/locks'
import { pageHref } from '../../api/routes'
import { host, useEffect, useLayoutEffect, useMemo, useQueryClient, useRef, useState } from '../../api/runtime'
import type { ResourcesWrite } from '../../api/v2'
import { parseV2Error, putResources, v2Key } from '../../api/v2'
import { Glyph } from '../../components/Glyph'
import type { ResourcesConfirmV2, ResourcesPolicyV2, ResourcesWriteResponseV2, SharedResourceV2 } from '../../types/api.generated'
import { Section } from './policyFields'
import type { ErrorField, ResourceDraft } from './ResourceForm'
import { DrainConfirm, ResourceForm, SlotChips, draftOf, draftSlots, isNumbered, missingPart, newDraft } from './ResourceForm'

const LOCK = 'host'
const RESOURCES_HREF = pageHref({ tab: 'resources' })

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`
const UNREADABLE = 'Saving is off until the resource list loads: a save replaces the whole list.'
const OUTDATED = "Saving is off: this host's Factonio is too old to check an edit against the current list. Update it."
const CHANGED = { field: 'form', message: 'The resource list changed since this edit was checked. Review it, then save again.' } as const

/** The policy read behind the shown resources: `current` when they are its own answer (false once a refresh failed, or
 * while one loads after the host dropped its cache), and its request error, if any. */
export interface PolicyRead { readonly current: boolean; readonly failure: string | null }

/** A configured resource (editable, never while a save is in flight), or a removed one still in use (shown only). */
function ResourceRow({ r, saving, onEdit }: { r: SharedResourceV2; saving: boolean; onEdit: () => void }) {
  const retiring = r.retiring.length
  return <li className="fc2-res-row" data-resource={r.name} data-configured={r.configured ? 'true' : 'false'}>
    <code key="n" className="fc2-mono fc2-res-name">{r.name}</code>
    <SlotChips key="s" slots={r.configured ? r.slots : r.retiring} numbered={isNumbered(r.configured ? r.slots : r.retiring)} />
    <span key="u" className="fc2-help">{r.configured ? `${r.in_use} of ${r.slots.length} in use` : 'Removed'}{r.queued > 0 ? <span key="q" className="fc2-tone" data-tone="warn">{`\u00a0· ${r.queued} waiting`}</span> : null}
      {retiring > 0 ? <span key="r" className="fc2-tone" data-tone="warn">{`\u00a0· ${plural(retiring, 'removed slot', 'removed slots')} finishing`}</span> : null}</span>
    {r.configured ? <button key="e" type="button" className="fc2-btn fc2-btn--sm" data-action="edit-resource" aria-label={`Edit ${r.name}`} disabled={saving} onClick={onEdit}>{'Edit'}</button> : null}
  </li>
}

function TabSwitch({ on, saving, onToggle }: { on: boolean; saving: boolean; onToggle: () => void }) {
  return <span className="fc2-res-actions">
    <label key="l" className="fc2-field fc2-field--inline fc2-res-switch">
      <input key="i" type="checkbox" role="switch" name="resources-tab" checked={on} disabled={saving} onChange={onToggle} />
      <span key="t">{'Show Resources tab'}</span>
    </label>
    {on ? <a key="a" className="fc2-nav-link" href={RESOURCES_HREF} onClick={e => { e.preventDefault(); host.navigate(RESOURCES_HREF) }}>{'Open ↗'}</a> : null}
  </span>
}

/** Every configured resource but the draft's own, as the `PUT` body expects it: the server marks which items are
 * configured capacity, so a removed resource still draining (`configured: false`) is never resubmitted. */
const othersOf = (resources: ResourcesPolicyV2, d: ResourceDraft): Record<string, readonly string[]> =>
  Object.fromEntries(resources.items.filter(r => r.configured && r.name !== d.original).map(r => [r.name, r.slots]))

/** What a replacement is built over: the configured resources and their slots (`null` when the list is not readable),
 * never live use, which changes without making a replacement stale. */
const configOf = (resources: ResourcesPolicyV2 | undefined): string | null =>
  resources === undefined || resources.error !== null ? null : JSON.stringify(resources.items.filter(r => r.configured).map(r => [r.name, r.slots]))

/** One unbroken run of readings with the same configuration, compared by identity: a list that changed or became
 * unreadable and came back is a new `Reading`. */
interface Reading { readonly config: string | null }

/** A replacement of the whole list, or the tab switch alone (`reading` null: it replaces nothing). */
interface Edit { readonly body: ResourcesWrite; readonly done: string; readonly reading: Reading | null }

/** A save the server found removing slots in use: the edit it previews, the drain confirmation and the draft
 * generation it belongs to. */
interface Busy { readonly edit: Edit; readonly confirm: ResourcesConfirmV2; readonly gen: number }

/** The latest `reading` and whether an edit was built from it: a tab switch always is, a replacement only while that
 * reading is readable and still the latest. */
function useReading(resources: ResourcesPolicyV2 | undefined) {
  const config = configOf(resources)
  const reading = useMemo<Reading>(() => ({ config }), [config])
  const latestRef = useRef(reading)
  // In the commit itself: a preview answered before the passive effects run must not still see the reading it replaced.
  useLayoutEffect(() => { latestRef.current = reading }, [reading])
  const fresh = (edit: Edit) => edit.reading === null || (edit.reading.config !== null && edit.reading === latestRef.current)
  return { reading, fresh, readable: () => latestRef.current.config !== null }
}

/** The most slots the server allows one resource, and the list a preview was made over. An older server sends neither
 * and checks neither: no slot name is built and no replacement is sent. */
const slotMax = (resources: { readonly max_slots?: number }): number => resources.max_slots ?? 0
const revisionOf = (confirm: { readonly revision?: string } | null): string | null => confirm?.revision ?? null

/** One owner `PUT` at a time; a failure shows its error only for the draft generation it belongs to, and one the server
 * refused because another list is in force also goes to `onConflict`. */
function useResourcesPut(ctx: PluginContext, current: (gen: number) => boolean, onConflict: (gen: number) => void) {
  const locks = usePendingLocks(ctx, 'resources')
  const [error, setError] = useState<{ field: ErrorField; message: string } | null>(null)
  const send = async (body: ResourcesWrite, confirmed: boolean, gen: number): Promise<ResourcesWriteResponseV2 | null> => {
    if (!locks.claim(LOCK)) return null
    setError(null)
    try {
      return await putResources(ctx, body, confirmed)
    } catch (err) {
      const failed = parseV2Error(err)
      if (current(gen)) setError(failed.code === 'conflict' ? CHANGED : { field: 'form', message: failed.message })
      if (failed.code === 'conflict') onConflict(gen)
      return null
    } finally {
      locks.release(LOCK)
    }
  }
  return { send, error, setError, locked: locks.has(LOCK) }
}

/**
 * One owner write at a time; a success refreshes the policy and the Resources board. A resource edit is previewed
 * first (`confirmed: false`): when the server reports busy slots it removes, `busy` holds its drain confirmation
 * until the owner confirms (`confirmDrain`); otherwise it is written at once. Every write belongs to the draft generation it started in
 * (`bump` starts a new one): a response for an older generation never installs choices, commits a superseded
 * preview, shows its error or closes the newer draft. `saving` covers the whole preview-then-commit flow.
 *
 * A replacement also belongs to the `reading` it was built from: it is previewed and committed only while that is
 * still the latest readable one (and the server previewed the same configuration), so a preview outlived by a changed
 * or unreadable list is dropped and the kept draft must be saved, and previewed, again. The server makes the same check
 * under its write lock against the previewed `revision`: an edit made elsewhere that this page has not read yet is a
 * conflict, which drops the confirmation, keeps the draft and reloads the list.
 */
function useResourcesWrite(ctx: PluginContext, latest: ResourcesPolicyV2 | undefined) {
  const client = useQueryClient()
  const [busy, setBusy] = useState<Busy | null>(null)
  const [flight, setFlight] = useState(false)
  const generationRef = useRef(0)
  const current = (gen: number) => gen === generationRef.current
  const refresh = () => { for (const key of ['policy', 'resources']) client.invalidateQueries({ queryKey: v2Key(key) }).catch(() => undefined) }
  const conflicted = (gen: number) => { if (current(gen)) { generationRef.current += 1; setBusy(null) } refresh() }
  const { send, error, setError, locked } = useResourcesPut(ctx, current, conflicted)
  const { reading, fresh, readable } = useReading(latest)
  const bump = () => { generationRef.current += 1; setBusy(null); setError(null) }
  // A confirmation over a list that changed, or was unreadable since (shown disabled), goes with the next readable one.
  const outlived = busy !== null && !flight && reading.config !== null && busy.edit.reading !== reading
  useEffect(() => {
    if (!outlived) return
    setBusy(null)
    setError(CHANGED)
  }, [outlived, setError])
  const commit = async (edit: Edit, gen: number, confirm: ResourcesConfirmV2 | null): Promise<boolean> => {
    if (!fresh(edit)) return false
    const revision = revisionOf(confirm)
    if (edit.reading !== null && revision === null) { setError({ field: 'form', message: OUTDATED }); return false }
    const res = await send(revision === null ? edit.body : { ...edit.body, revision }, true, gen)
    if (res === null) return false
    refresh()
    host.notify({ kind: 'success', message: edit.done })
    if (!current(gen)) return false  // written, but a newer draft is open: it stays
    setBusy(null)
    return true
  }
  const preview = async (edit: Edit, gen: number): Promise<boolean> => {
    if (edit.reading === null) return commit(edit, gen, null)
    if (!fresh(edit)) return false
    const previewed = await send(edit.body, false, gen)
    if (previewed === null || !current(gen) || !readable()) return false
    if (!fresh(edit) || configOf(previewed.resources) !== edit.reading.config) { setError(CHANGED); refresh(); return false }
    if (previewed.confirm !== null && previewed.confirm.affected.length > 0) { setBusy({ edit, confirm: previewed.confirm, gen }); return false }
    return commit(edit, gen, previewed.confirm)
  }
  const flow = async (run: Promise<boolean>): Promise<boolean> => {
    setFlight(true)
    try { return await run } finally { setFlight(false) }
  }
  const write = (body: ResourcesWrite, done: string) => flow(preview({ body, done, reading: body.resources === undefined ? null : reading }, generationRef.current))
  const confirmDrain = () => busy === null || !current(busy.gen) ? Promise.resolve(false) : flow(commit(busy.edit, busy.gen, busy.confirm))
  return { write, confirmDrain, busy, bump, error, setError, saving: flight || locked }
}

const drainConfirm = (busy: Busy | null, saving: boolean, blocked: string | null, onSave: () => void, onBack: () => void): ReactNode =>
  busy === null ? null : <DrainConfirm key="busy" confirm={busy.confirm} saving={saving} blocked={blocked} onSave={onSave} onBack={onBack} />

/** The configured resource `d` edits, if the list still has it: a removed one still draining is not configured. */
const editedOf = (resources: ResourcesPolicyV2, d: ResourceDraft): SharedResourceV2 | undefined =>
  resources.items.find(r => r.configured && r.name === d.original)

/** Why the open draft's resource is not configured in the latest list (removed elsewhere, or the list is unreadable) and
 * what saving adds: the original only under its own name, else just the draft's name; null while it is configured. */
function staleNote(resources: ResourcesPolicyV2, d: ResourceDraft): string | null {
  if (resources.error !== null) return `The resource list couldn't be read; your draft is kept.`
  if (d.original === null || editedOf(resources, d) !== undefined) return null
  const gone = `${d.original} is no longer configured`
  const name = d.name.trim()
  if (name === d.original) return `${gone}; saving adds it back.`
  return name === '' || Object.hasOwn(othersOf(resources, d), name) ? `${gone}.` : `${gone}; saving adds ${name}, not ${d.original}.`
}

/** Where the open draft renders: in its resource's row while the shown list has it configured, else on its own (a new
 * resource, or one removed since, whose own row stays while it drains); Add stays reachable unless a draft sits in a row. */
function placement(resources: ResourcesPolicyV2, draft: ResourceDraft | null): { alone: boolean; add: boolean } {
  if (draft === null) return { alone: false, add: true }
  const inRow = editedOf(resources, draft) !== undefined
  return { alone: !inRow, add: !inRow && draft.original !== null }
}

/** The latest reading's error (over the last good list when `stale`) or that it is `loading` again, and "none
 * configured" only for an error-free empty list: an unreadable list is never shown as no capacity. */
function SectionNotes({ error, loading, stale, empty }: { error: string | null; loading: boolean; stale: boolean; empty: boolean }) {
  return <>
    {error === null ? null : <p key="w" className="fc2-note" data-tone="warn" role={stale ? 'alert' : undefined} data-reading-error="true"><Glyph kind="dia" />{` ${error}`}{stale ? <span key="s" className="fc2-help">{' Showing the last good reading; retrying.'}</span> : null}</p>}
    {loading ? <p key="l" className="fc2-help" role="status">{'Reading the resource list again. Showing the last good reading.'}</p> : null}
    {empty && !loading && error === null ? <p key="none" className="fc2-help">{'No shared resources are configured.'}</p> : null}
  </>
}

/** The latest reading (`resources`, under the policy read's request error when that failed) and what is `shown`: the
 * last good one (`useLastGood`) while the latest carries an error. A save replaces the whole list, so it is `blocked`
 * while the list is not readable rather than drop what it can't see. */
function viewOf(served: ResourcesPolicyV2, good: ResourcesPolicyV2 | null, read: PolicyRead) {
  const resources = read.failure === null ? served : { ...served, error: `Couldn't refresh: ${read.failure}` }
  const shown = resources.error !== null && good !== null ? good : resources
  const loading = !read.current && read.failure === null
  const blocked = !read.current || resources.error !== null ? UNREADABLE : slotMax(resources) === 0 ? OUTDATED : null
  return { resources, shown, loading, stale: loading || shown !== resources, blocked }
}

interface BodyProps {
  readonly shown: ResourcesPolicyV2; readonly stale: boolean; readonly draft: ResourceDraft | null; readonly alone: boolean
  readonly saving: boolean; readonly form: (d: ResourceDraft) => ReactNode; readonly onEdit: (r: SharedResourceV2) => void
}

/** The shown list's rows (the open draft in its own row) and a draft that has no row; `stale` marks a retained list. */
function SectionBody({ shown, stale, draft, alone, saving, form, onEdit }: BodyProps) {
  return <div className="fc2-res-body" data-stale={stale ? 'true' : 'false'}>
    <ul key="rows" className="fc2-res-rows">{shown.items.map(r => (draft !== null && !alone && draft.original === r.name
      ? <li key={r.name} className="fc2-res-row fc2-res-row--edit">{form(draft)}</li>
      : <ResourceRow key={r.name} r={r} saving={saving} onEdit={() => onEdit(r)} />))}</ul>
    {draft !== null && alone ? form(draft) : null}
  </div>
}

const AddButton = ({ saving, onAdd }: { saving: boolean; onAdd: () => void }) =>
  <button type="button" className="fc2-btn fc2-btn--sm fc2-res-add" data-action="add-resource" disabled={saving} onClick={onAdd}><Glyph kind="plus" />{' Add resource'}</button>

/**
 * "Shared resources": the owner's host-wide slots (`settings.resources`) with live use, a form that creates or edits
 * one resource (the server validates and stores the whole set), and the owner's Resources tab switch. Absent on an
 * older backend that omits ``resources``. A reading carrying its own `error` (no items, `useLastGood`) and a policy
 * `read` that failed or is loading again both keep the last good list on show, marked stale; saves stay off until a
 * readable list arrives, and every write is built from the latest reading, never the retained one.
 */
export function ResourcesSection({ ctx, resources: served, read }: { ctx: PluginContext; resources: ResourcesPolicyV2 | undefined; read: PolicyRead }) {
  const [draft, setDraft] = useState<ResourceDraft | null>(null)
  const { write, confirmDrain, busy, bump, error, setError, saving } = useResourcesWrite(ctx, read.current ? served : undefined)
  const good = useLastGood(served)
  if (served === undefined) return null
  const { resources, shown, loading, stale, blocked } = viewOf(served, good, read)
  const open = (d: ResourceDraft | null) => { bump(); setDraft(d) }
  /** Close the draft once its write succeeded (`write` / `confirmDrain` answer false when a newer draft replaced it). */
  const finish = (pending: Promise<boolean>) => { void pending.then(ok => { if (ok) open(null) }) }
  const save = (e: FormEvent<HTMLFormElement>, d: ResourceDraft) => {
    e.preventDefault()
    if (saving || blocked !== null || missingPart(d, slotMax(resources)) !== null) return
    const name = d.name.trim()
    const others = othersOf(resources, d)
    if (Object.hasOwn(others, name)) setError({ field: 'name', message: `Another resource is named ${name}.` })
    else finish(write({ resources: { ...others, [name]: draftSlots(d) } }, `Saved ${name}`))
  }
  const remove = (d: ResourceDraft) => { if (blocked === null) finish(write({ resources: othersOf(resources, d) }, `Removed ${d.original ?? ''}`)) }
  const choice = drainConfirm(busy, saving, blocked, () => finish(confirmDrain()), bump)
  const form = (d: ResourceDraft): ReactNode => <ResourceForm key="form" d={d} usage={editedOf(shown, d)} hints={resources} max={slotMax(resources)} onChange={next => { bump(); setDraft(next) }} error={error} saving={saving}
    busy={choice} note={staleNote(resources, d)} blocked={blocked} onSubmit={e => save(e, d)} onCancel={() => open(null)} onRemove={() => remove(d)} />
  const where = placement(shown, draft)
  const toggle = () => { void write({ tab: !resources.tab }, resources.tab ? 'Resources tab hidden' : 'Resources tab shown') }
  return <Section id="fc2-pr-h" title="Shared resources" aside={<TabSwitch on={resources.tab} saving={saving} onToggle={toggle} />}>
    <p key="n" className="fc2-help">{'Hooks that claim a resource take turns for its slots across every Workstream on this host. Only the host owner can change them.'}</p>
    <SectionNotes key="notes" error={resources.error} loading={loading} stale={stale} empty={shown.items.length === 0 && draft === null} />
    <SectionBody key="body" shown={shown} stale={stale} draft={draft} alone={where.alone} saving={saving} form={form} onEdit={r => open(draftOf(r.name, r.slots))} />
    {draft === null && error !== null ? <p key="e" className="fc2-err" role="alert">{error.message}</p> : null}
    {where.add ? <AddButton key="add" saving={saving} onAdd={() => open(newDraft())} /> : null}
  </Section>
}
