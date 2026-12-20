import type { PluginContext } from '@hermes/plugin-sdk'
import type { FormEvent, ReactNode } from 'react'
import { usePendingLocks } from '../../api/locks'
import { pageHref } from '../../api/routes'
import { host, useQueryClient, useRef, useState } from '../../api/runtime'
import type { ResourcesWrite } from '../../api/v2'
import { parseV2Error, putResources, v2Key } from '../../api/v2'
import { Glyph } from '../../components/Glyph'
import type { ResourcesConfirmV2, ResourcesPolicyV2, ResourcesWriteResponseV2, SharedResourceV2 } from '../../types/api.generated'
import { Section } from './policyFields'
import type { ErrorField, ResourceDraft } from './ResourceForm'
import { BusyChoice, ResourceForm, SlotChips, draftOf, draftSlots, isNumbered, newDraft } from './ResourceForm'

const LOCK = 'host'
const RESOURCES_HREF = pageHref({ tab: 'resources' })

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`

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

/** A save the server found removing slots in use: the write it previews, the owner's choices for those hooks and the
 * draft generation it belongs to. */
interface Busy { readonly body: ResourcesWrite; readonly done: string; readonly confirm: ResourcesConfirmV2; readonly gen: number }

/**
 * One owner write at a time; a success refreshes the policy and the Resources board. A resource edit is previewed
 * first (`confirmed: false`): when the server reports busy slots it removes, `busy` holds its choices until the owner
 * picks one (`choose`); otherwise it is written at once. Every write belongs to the draft generation it started in
 * (`bump` starts a new one): a response for an older generation never installs choices, commits a superseded
 * preview, shows its error or closes the newer draft. `saving` covers the whole preview-then-commit flow.
 */
function useResourcesWrite(ctx: PluginContext) {
  const client = useQueryClient()
  const locks = usePendingLocks(ctx, 'resources')
  const [error, setError] = useState<{ field: ErrorField; message: string } | null>(null)
  const [busy, setBusy] = useState<Busy | null>(null)
  const [flight, setFlight] = useState(false)
  const generationRef = useRef(0)
  const current = (gen: number) => gen === generationRef.current
  const bump = () => { generationRef.current += 1; setBusy(null); setError(null) }
  const send = async (body: ResourcesWrite, confirmed: boolean, gen: number): Promise<ResourcesWriteResponseV2 | null> => {
    if (!locks.claim(LOCK)) return null
    setError(null)
    try {
      return await putResources(ctx, body, confirmed)
    } catch (err) {
      if (current(gen)) setError({ field: 'form', message: parseV2Error(err).message })
      return null
    } finally {
      locks.release(LOCK)
    }
  }
  const commit = async (body: ResourcesWrite, done: string, gen: number): Promise<boolean> => {
    const res = await send(body, true, gen)
    if (res === null) return false
    for (const key of ['policy', 'resources']) client.invalidateQueries({ queryKey: v2Key(key) }).catch(() => undefined)
    host.notify({ kind: 'success', message: res.stopping > 0 ? `${done}; stopping ${plural(res.stopping, 'hook', 'hooks')}` : done })
    if (!current(gen)) return false  // written, but a newer draft is open: it stays
    setBusy(null)
    return true
  }
  const preview = async (body: ResourcesWrite, done: string, gen: number): Promise<boolean> => {
    if (body.resources === undefined) return commit(body, done, gen)
    const previewed = await send(body, false, gen)
    if (previewed === null || !current(gen)) return false
    if (previewed.confirm !== null && previewed.confirm.affected.length > 0) { setBusy({ body, done, confirm: previewed.confirm, gen }); return false }
    return commit(body, done, gen)
  }
  const flow = async (run: Promise<boolean>): Promise<boolean> => {
    setFlight(true)
    try { return await run } finally { setFlight(false) }
  }
  const write = (body: ResourcesWrite, done: string) => flow(preview(body, done, generationRef.current))
  const choose = (stop: boolean) => busy === null || !current(busy.gen) ? Promise.resolve(false)
    : flow(commit({ ...busy.body, ...(stop ? { stop: true } : {}) }, busy.done, busy.gen))
  return { write, choose, busy, bump, error, setError, saving: flight || locks.has(LOCK) }
}

const busyChoice = (busy: Busy | null, saving: boolean, onChoose: (stop: boolean) => void, onBack: () => void): ReactNode =>
  busy === null ? null : <BusyChoice key="busy" confirm={busy.confirm} saving={saving} onChoose={onChoose} onBack={onBack} />

/**
 * "Shared resources": the owner's host-wide slots (`settings.resources`) with live use, a form that creates or edits
 * one resource (the server validates and stores the whole set), and the owner's Resources tab switch. Absent on an
 * older backend that omits ``resources``.
 */
export function ResourcesSection({ ctx, resources }: { ctx: PluginContext; resources: ResourcesPolicyV2 | undefined }) {
  const [draft, setDraft] = useState<ResourceDraft | null>(null)
  const { write, choose, busy, bump, error, setError, saving } = useResourcesWrite(ctx)
  if (resources === undefined) return null
  const open = (d: ResourceDraft | null) => { bump(); setDraft(d) }
  /** Close the draft once its write succeeded (`write` / `choose` answer false when a newer draft replaced it). */
  const finish = (pending: Promise<boolean>) => { void pending.then(ok => { if (ok) open(null) }) }
  const save = (e: FormEvent<HTMLFormElement>, d: ResourceDraft) => {
    e.preventDefault()
    if (saving) return
    const name = d.name.trim()
    const others = othersOf(resources, d)
    if (Object.hasOwn(others, name)) setError({ field: 'name', message: `Another resource is named ${name}.` })
    else finish(write({ resources: { ...others, [name]: draftSlots(d) } }, `Saved ${name}`))
  }
  function usage(d: ResourceDraft) { return resources?.items.find(r => r.name === d.original) }
  const choice = busyChoice(busy, saving, stop => finish(choose(stop)), bump)
  const form = (d: ResourceDraft): ReactNode => <ResourceForm key="form" d={d} usage={usage(d)} hints={resources} onChange={next => { bump(); setDraft(next) }} error={error} saving={saving}
    busy={choice} onSubmit={e => save(e, d)} onCancel={() => open(null)} onRemove={() => finish(write({ resources: othersOf(resources, d) }, `Removed ${d.original ?? ''}`))} />
  const toggle = () => { void write({ tab: !resources.tab }, resources.tab ? 'Resources tab hidden' : 'Resources tab shown') }
  return <Section id="fc2-pr-h" title="Shared resources" aside={<TabSwitch on={resources.tab} saving={saving} onToggle={toggle} />}>
    <p key="n" className="fc2-help">{'Hooks that claim a resource take turns for its slots across every Workstream on this host. Only the host owner can change them.'}</p>
    {resources.error === null ? null : <p key="w" className="fc2-note" data-tone="warn"><Glyph kind="dia" />{` ${resources.error}`}</p>}
    {resources.items.length === 0 && draft === null ? <p key="none" className="fc2-help">{'No shared resources are configured.'}</p> : null}
    <div key="body" className="fc2-res-body">
    <ul key="rows" className="fc2-res-rows">{resources.items.map(r => (draft?.original === r.name
      ? <li key={r.name} className="fc2-res-row fc2-res-row--edit">{form(draft)}</li>
      : <ResourceRow key={r.name} r={r} saving={saving} onEdit={() => open(draftOf(r.name, r.slots))} />))}</ul>
    {draft !== null && draft.original === null ? form(draft) : null}
    </div>
    {draft === null && error !== null ? <p key="e" className="fc2-err" role="alert">{error.message}</p> : null}
    {draft === null ? <button key="add" type="button" className="fc2-btn fc2-btn--sm fc2-res-add" data-action="add-resource" disabled={saving} onClick={() => open(newDraft())}><Glyph kind="plus" />{' Add resource'}</button> : null}
  </Section>
}
