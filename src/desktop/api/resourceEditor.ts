// The Shared Resources draft of a plugin context: a whole-list replacement the owner edits, has the server preview and
// then confirms. It outlives its view, so a tab switch or a policy failure keeps the input. A preview's proof is dropped
// for good on any edit, failure, lost permission or changed host list, and an answer to an older draft is ignored. The
// server owns every rule about names and capacities; only a capacity JSON cannot carry exactly is refused here.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { ResourceConfirmRequest, ResourceLimitV2, ResourcePreviewRequest, ResourceReplacementResponse } from '../types/api.generated'
import { Emitter, storeFor, useSubscribed } from './locks'
import { UNREADABLE, isPoolList, readFailure, resourceFeedFor } from './resources'
import type { ResourceFeed } from './resources'
import { parseV2Error, putResources } from './v2'
import type { V2ClientError } from './v2'

export type PoolField = 'name' | 'capacity'
/** One draft row, exactly as typed. */
export interface PoolRow { readonly id: number; readonly name: string; readonly capacity: string }
export type PolicyHealth = 'ok' | 'failed' | 'loading'
/** Why review and confirmation are unavailable; `retry` when reading again may help. */
export interface EditBlock { readonly text: string; readonly retry: boolean }
/** One pool that differs between two lists: null where it is absent. */
export interface PoolChange { readonly name: string; readonly from: number | null; readonly to: number | null }

interface HostList { readonly revision: string; readonly pools: readonly ResourceLimitV2[] }
type Reply = { readonly data: ResourceReplacementResponse } | { readonly error: V2ClientError }
/** The last save: its list and revision, the first read `seq` that reflects it, and the manual refreshes before it. */
interface Saved extends HostList { readonly after: number; readonly refreshes: number }
interface Review { readonly pools: readonly ResourceLimitV2[]; readonly preview: string }

const limitsOf = (pools: readonly ResourceLimitV2[]): ResourceLimitV2[] => pools.map(({ name, capacity }) => ({ name, capacity }))

/** What changed from `before` to `after`, by name. */
export function poolChanges(before: readonly ResourceLimitV2[], after: readonly ResourceLimitV2[]): PoolChange[] {
  const at = (pools: readonly ResourceLimitV2[], name: string) => pools.find(p => p.name === name)?.capacity ?? null
  const names = [...new Set([...before, ...after].map(p => p.name))].sort()
  return names.map(name => ({ name, from: at(before, name), to: at(after, name) })).filter(c => c.from !== c.to)
}

/** Digits only and exact as a JSON integer (no sign, exponent, padding or rounding); the server checks the range. */
const isExact = (text: string): boolean => /^\d+$/.test(text) && Number.isSafeInteger(Number(text)) && String(Number(text)) === text

const FIELD_REFUSAL_RE = /^resources\[(\d+)\]\.(name|capacity) ([\s\S]+)$/
const LABEL: Readonly<Record<PoolField, string>> = { name: 'Name', capacity: 'Capacity' }

export class ResourceEditor extends Emitter {
  /** The open draft, else null. */
  rows: readonly PoolRow[] | null = null
  review: Review | null = null
  pending: 'checking' | 'saving' | null = null
  errors: ReadonlyMap<number, Partial<Record<PoolField, string>>> = new Map()
  /** The last refusal or failure of a check or save, until the next check or cancel. */
  failure: string | null = null
  /** The announced progress or result. */
  notice = ''
  /** The host list the draft replaces. */
  base: HostList = { revision: '', pools: [] }
  private saved: Saved | null = null
  private policy: PolicyHealth = 'loading'
  private writable = false
  private stuck = false
  /** Bumped whenever a proof becomes obsolete: a check that started before is ignored. */
  private generation = 0
  private nextId = 1
  private focusKey: string | null = null

  constructor(private readonly ctx: PluginContext, readonly feed: ResourceFeed) {
    super()
    feed.subscribe(() => this.settle())
  }

  /** What the view knows beyond the feed: both capabilities served, and the last policy read. */
  guard(writable: boolean, policy: PolicyHealth): void {
    if (writable === this.writable && policy === this.policy) return
    this.writable = writable
    this.policy = policy
    this.settle()
  }

  /** The view is gone: a review left behind is never confirmable later (a save already sent still completes). */
  leave(): void {
    if (this.pending === 'saving') return
    this.dropReview()
    this.emit()
  }

  get mayEdit(): boolean { return this.writable && this.feed.reading?.data.can_edit === true }

  /** The configured list to show: what was just saved until a later reading replaces it. */
  get current(): readonly ResourceLimitV2[] {
    const reading = this.feed.reading
    if (this.saved !== null && (reading === null || reading.seq < this.saved.after)) return this.saved.pools
    return reading?.data.resources ?? []
  }

  /** The latest reading names another host list than the draft replaces. */
  get changed(): boolean {
    const reading = this.feed.reading
    return this.rows !== null && reading !== null && reading.data.revision !== this.base.revision
  }

  get block(): EditBlock | null {
    const { error } = this.feed
    if (!this.writable) return { text: 'This server no longer supports editing host pools.', retry: false }
    if (error !== null) return { text: `Could not refresh resources. ${readFailure(error)}`, retry: true }
    if (this.feed.reading !== null && !this.mayEdit) return { text: 'You no longer have permission to edit pools.', retry: true }
    if (this.policy === 'failed') return { text: 'Could not refresh factory policy.', retry: true }
    if (this.policy === 'loading') return { text: 'Loading factory policy…', retry: false }
    return this.feed.healthy ? null : { text: 'Reloading host pools…', retry: false }
  }

  /** The fields accept input: not while a request runs or without permission. A failed read keeps them editable. */
  get frozen(): boolean { return this.pending !== null || !this.mayEdit }

  get ready(): boolean { return this.rows !== null && this.pending === null && this.block === null && !this.changed }

  /** The control to focus after the change just made, once. */
  takeFocus(): string | null {
    const key = this.focusKey
    this.focusKey = null
    return key
  }

  open(): void {
    const reading = this.feed.reading
    if (this.rows !== null || reading === null || this.block !== null) return
    this.base = { revision: reading.data.revision, pools: limitsOf(reading.data.resources) }
    this.rows = this.base.pools.map(p => ({ id: this.nextId++, name: p.name, capacity: String(p.capacity) }))
    this.stuck = false
    this.notice = ''
    this.focusFirst()
    this.emit()
  }

  edit(id: number, field: PoolField, value: string): void {
    if (this.rows === null || this.frozen) return
    this.change(this.rows.map(r => (r.id === id ? { ...r, [field]: value } : r)))
    this.errors = new Map([...this.errors].map(([row, e]) => [row, row === id ? { ...e, [field]: undefined } : e]))
    this.emit()
  }

  add(): void {
    if (this.rows === null || this.frozen) return
    const id = this.nextId++
    this.change([...this.rows, { id, name: '', capacity: '' }])
    this.focusKey = `name:${id}`
    this.emit()
  }

  remove(id: number): void {
    if (this.rows === null || this.frozen) return
    const at = this.rows.findIndex(r => r.id === id)
    this.change(this.rows.filter(r => r.id !== id))
    const next = this.rows[at]
    this.focusKey = next === undefined ? 'add' : `name:${next.id}`
    this.emit()
  }

  back(): void {
    if (this.review === null || this.pending !== null) return
    this.dropReview()
    this.focusFirst()
    this.emit()
  }

  cancel(): void {
    if (this.rows === null || this.pending !== null) return
    this.close()
    this.emit()
  }

  /** Compare the draft with the latest host list from now on. Nothing is merged or written; a new review is required. */
  keepAgainstLatest(): void {
    const reading = this.feed.reading
    if (!this.changed || reading === null || this.pending !== null || this.block !== null) return
    this.base = { revision: reading.data.revision, pools: limitsOf(reading.data.resources) }
    this.settle()
    this.notice = 'Draft kept. Review it against the latest host list.'
    this.focusKey = 'check'
    this.emit()
  }

  /** Ask the server to preview the draft; writes nothing. */
  async check(): Promise<void> {
    const rows = this.rows
    if (rows === null || !this.ready || this.review !== null || this.refuseInexact(rows)) return
    const { revision } = this.base
    const generation = ++this.generation
    const resources = rows.map(r => ({ name: r.name, capacity: Number(r.capacity) }))
    const reply = await this.send('checking', { revision, resources, confirmed: false })
    if (generation !== this.generation) {
      this.notice = ''
      this.stuck = true
    } else if ('error' in reply) this.refuse(reply.error, rows.map(r => r.id), 'Could not check the replacement.')
    else if (reply.data.revision !== revision || !reply.data.preview) this.refuse(UNREADABLE, [], 'Could not check the replacement.')
    else {
      this.review = { pools: limitsOf(reply.data.resources), preview: reply.data.preview }
      this.notice = ''
      this.focusKey = 'review'
    }
    this.settle()
  }

  /** Save exactly the reviewed terms with their proof. */
  async confirm(): Promise<void> {
    const { review, rows } = this
    if (review === null || rows === null || !this.ready) return
    const terms = { revision: this.base.revision, resources: [...review.pools], preview: review.preview }
    const reply = await this.send('saving', { ...terms, confirmed: true })
    if ('error' in reply) this.refuse(reply.error, review.pools.map(p => rows.find(r => r.name === p.name)?.id), 'Save not verified.')
    else {
      this.close()
      this.saved = { pools: limitsOf(reply.data.resources), revision: reply.data.revision, after: this.feed.supersede(), refreshes: this.feed.refreshes }
      this.notice = 'Host pools saved.'
    }
    this.settle()
  }

  /** The one request in flight: its readable answer to the step asked for, else its error. */
  private async send(pending: 'checking' | 'saving', body: ResourcePreviewRequest | ResourceConfirmRequest): Promise<Reply> {
    this.pending = pending
    this.notice = pending === 'saving' ? 'Saving…' : 'Checking…'
    this.failure = null
    this.errors = new Map()
    this.emit()
    try {
      const data = await putResources(this.ctx, body)
      return data?.confirmed === body.confirmed && isPoolList(data.resources) ? { data } : { error: UNREADABLE }
    } catch (err) {
      return { error: parseV2Error(err) }
    } finally {
      this.pending = null
    }
  }

  private change(rows: readonly PoolRow[]): void {
    this.rows = rows
    this.notice = ''
    this.dropReview()
  }

  private close(): void {
    this.rows = null
    this.errors = new Map()
    this.failure = null
    this.notice = ''
    this.focusKey = 'edit'
    this.dropReview()
  }

  private dropReview(): void {
    this.review = null
    this.generation++
  }

  private focusFirst(): void {
    const first = this.rows?.[0]
    this.focusKey = first === undefined ? 'add' : `name:${first.id}`
  }

  private refuseInexact(rows: readonly PoolRow[]): boolean {
    const bad = rows.filter(r => !isExact(r.capacity))
    if (bad[0] === undefined) return false
    const text = `Capacity is invalid. ${this.feed.reading?.data.capacity_hint ?? ''}`.trim()
    this.errors = new Map(bad.map(r => [r.id, { capacity: text }]))
    this.failure = null
    this.notice = ''
    this.focusKey = `capacity:${bad[0].id}`
    this.emit()
    return true
  }

  /** A failed check or save: its proof is gone. A `422` names the draft; anything else first needs a newer reading.
   * `ids` are the rows of the pools sent, in the order sent; `unknown` leads a failure without a definite refusal. */
  private refuse({ status, message }: V2ClientError, ids: readonly (number | undefined)[], unknown: string): void {
    this.dropReview()
    this.notice = ''
    if (status === 422) return this.refuseDraft(message, ids)
    this.failure = status !== null && status >= 400 && status < 500 ? message : `${unknown} ${message}`
    this.feed.supersede()
  }

  private refuseDraft(message: string, ids: readonly (number | undefined)[]): void {
    const at = FIELD_REFUSAL_RE.exec(message)
    const id = at === null ? undefined : ids[Number(at[1])]
    if (at === null || id === undefined) {
      this.failure = message
      return
    }
    const field = at[2] as PoolField
    this.errors = new Map([[id, { [field]: `${LABEL[field]} ${at[3]}` }]])
    this.focusKey = `${field}:${id}`
  }

  /** Drop a saved notice that no longer describes the page: after a manual refresh, or, once a read has reflected the
   * save, a failed read or another list. Until then a failed read leaves the save reported beside its own warning. */
  private retireSaved(): void {
    const { rows, saved, feed: { reading, error, refreshes } } = this
    if (rows !== null || saved === null) return
    const moved = reading !== null && reading.seq >= saved.after && (error !== null || reading.data.revision !== saved.revision)
    if (moved || refreshes !== saved.refreshes) this.notice = ''
  }

  /** Re-derive what the latest reads allow: a draft that cannot be confirmed now loses its review for good. */
  private settle(): void {
    this.retireSaved()
    const stuck = this.rows !== null && (this.block !== null || this.changed)
    if (stuck && this.pending !== 'saving') this.dropReview()
    if (this.pending === null && stuck !== this.stuck) {
      this.stuck = stuck
      if (this.rows !== null) this.notice = stuck ? '' : 'Host list unchanged. Review your draft again.'
    }
    this.emit()
  }
}

const editors = new WeakMap<object, Map<string, ResourceEditor>>()

/** The one draft of this `register(ctx)`, re-rendering the caller on every change. */
export const useResourceEditor = (ctx: PluginContext): ResourceEditor =>
  useSubscribed(storeFor(editors, ctx, 'resources', () => new ResourceEditor(ctx, resourceFeedFor(ctx))))
