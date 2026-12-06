import type { PluginContext, QueryClient, UseQueryResult } from '@hermes/plugin-sdk'
import type { ChangeEvent, FormEvent, KeyboardEvent, ReactNode, RefObject } from 'react'
import { REPOS_QUERY_KEY } from '../../api/queries'
import { host, useEffect, useQueryClient, useRef, useState } from '../../api/runtime'
import { AlertIcon } from '../../components/Icons'
import { hasCiPreGate, resolveGateVerifyOnCi } from '../../pure/checks'
import { CI_PREGATE_OPTIONS, DESIGN_APPROVAL_OPTIONS, DESIGN_PROVIDER_OPTIONS, MERGE_METHOD_OPTIONS, MERGE_POLICY_OPTIONS, PUBLISH_POLICY_OPTIONS, REPO_FIELD_LABELS, RIGOR_OPTIONS } from '../../pure/constants'
import { repoForgeText } from '../../pure/forge'
import { plural } from '../../pure/formatters'
import { rigorFieldHint } from '../../pure/repoCells'
import { ciPreGateHint, describeSaveError, inheritedMergeMethod, mergeMethodHint, repoDraftChanges, seedRepoDraft, validateRepoDraft } from '../../pure/repos'
import type { Repo, RepoDefaults, RepoDraft, RepoField, ReposPayload } from '../../types/domain'
import { RepoPanel, RepoPanelHead } from './RepoPanel'

type RepoSaveError = ReturnType<typeof describeSaveError>

type RepoDraftErrors = ReturnType<typeof validateRepoDraft>

/** Props every editor control receives from `field(...)`. */
interface RepoControlProps {
  id: string
  name: RepoField
  'aria-invalid': 'true' | undefined
  'aria-describedby': string
  value: string
  onChange: (ev: ChangeEvent<HTMLInputElement | HTMLSelectElement>) => void
}

interface RepoFieldSpec {
  name: RepoField
  label: string
  hint: ReactNode
  control: (props: RepoControlProps) => ReactNode
}

type RepoFieldRenderer = (spec: RepoFieldSpec) => ReactNode

type RepoSelectFactory = (options: readonly string[], inheritLabel?: string | null, unknownLabel?: string) => (props: RepoControlProps) => ReactNode

const repoEdMono = (v: ReactNode) => <span className="fc-mono">{v}</span>

function providerHint(draft: { design_provider?: string | null }, defaults: RepoDefaults): ReactNode {
  const globalProvider = defaults?.design_provider || 'hermes'
  const target = draft.design_provider || globalProvider
  if (target === 'off') return 'Design phase is skipped.'
  if (target === 'auto') return ['Legacy ', repoEdMono('auto'), ' resolves to ', repoEdMono('hermes'), '.']
  if (draft.design_provider) {
    return ['Resolves to ', repoEdMono(draft.design_provider), ' (overrides global ', repoEdMono(globalProvider), ').']
  }
  return ['Currently resolves to ', repoEdMono(target), '.']
}

interface RepoEdRefs {
  branch: RefObject<HTMLInputElement | null>
  rounds: RefObject<HTMLInputElement | null>
  rebuild: RefObject<HTMLInputElement | null>
}

// Client-side validation failed: focus the first invalid text control (branch, rounds, rebuild).
function focusFirstInvalid(found: RepoDraftErrors, refs: RepoEdRefs) {
  if (found.default_branch) refs.branch.current?.focus?.()
  else if (found.max_retries) refs.rounds.current?.focus?.()
  else if (found.generated_rebuild_command) refs.rebuild.current?.focus?.()
}

function refreshRepos(queryClient: QueryClient, reposQ: UseQueryResult<ReposPayload>) {
  try {
    if (typeof queryClient?.invalidateQueries === 'function') queryClient.invalidateQueries({ queryKey: REPOS_QUERY_KEY })
    else reposQ?.refetch?.()
  } catch { /* refresh is best-effort; the 30s poll catches up */ }
}

function saveErrorAlert(apiError: RepoSaveError) {
  return <div className="fc-alert" role="alert">
    <AlertIcon />
    {apiError.status
        ? <span>
          <b>{`Couldn’t save (${apiError.status}).`}</b>
          {` ${apiError.detail} Your changes are still here.`}
        </span>
        : <span><b>{'Couldn’t save.'}</b>{' Network error. Your changes are still here.'}</span>}
  </div>
}

// Footer status line: saving > API error > validation errors > unsaved changes.
function repoEdMessage(saving: boolean, apiError: RepoSaveError | null, errorCount: number, changed: readonly string[]): { msg: ReactNode; msgClass: string } {
  const count = changed.length
  if (saving) return { msg: `Saving ${plural(count, 'change', 'changes')}…`, msgClass: 'fc-ed-msg' }
  if (apiError) return { msg: saveErrorAlert(apiError), msgClass: 'fc-ed-msg' }
  if (errorCount) return { msg: `Fix ${plural(errorCount, 'field', 'fields')} to save.`, msgClass: 'fc-ed-msg fc-ed-msg--err' }
  if (count) {
    return { msg: `${plural(count, 'unsaved change', 'unsaved changes')} · ${changed.map(k => REPO_FIELD_LABELS[k] || k).join(', ')}`, msgClass: 'fc-ed-msg fc-ed-msg--dirty' }
  }
  return { msg: '', msgClass: 'fc-ed-msg' }
}

function rigorSelect(defaults: RepoDefaults) {
  return (props: RepoControlProps) => <select {...props} className="fc-input">
    {[
      <option key="__inherit" value="">{`Inherit (${defaults?.default_rigor || 'standard'})`}</option>,
      ...RIGOR_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>),
      props.value && !RIGOR_OPTIONS.some(([v]) => v === props.value)
        ? <option key={props.value} value={props.value}>{props.value}</option>
        : null
    ]}
  </select>
}

interface RepoEdPolicyCtx {
  methodHint: ReactNode
  inheritMethod: string | null
  branchRef: RefObject<HTMLInputElement | null>
  roundsRef: RefObject<HTMLInputElement | null>
}

function repoEdPolicyRow(field: RepoFieldRenderer, select: RepoSelectFactory, { methodHint, inheritMethod, branchRef, roundsRef }: RepoEdPolicyCtx) {
  return <div key="r1" className="fc-ed-row fc-ed-row--5" data-row="policy">
    {field({
        name: 'default_branch',
        label: 'Default branch',
        hint: 'No spaces, “..”, or leading “-”.',
        control: (props: RepoControlProps) => <input {...props} ref={branchRef} className="fc-input fc-mono" type="text" spellCheck={false} autoComplete="off" />
      })}
    {field({
        name: 'merge_policy',
        label: 'Merge policy',
        hint: 'auto merges when checks pass; ask waits for you.',
        control: select(MERGE_POLICY_OPTIONS)
      })}
    {field({
        name: 'merge_method',
        label: 'Merge method',
        hint: methodHint,
        control: select(MERGE_METHOD_OPTIONS, `Inherit (${inheritMethod || 'unknown'})`)
      })}
    {field({
        name: 'publish_policy',
        label: 'Publish policy',
        hint: 'auto pushes and opens a PR once verified; ask keeps work local until you approve.',
        control: select(PUBLISH_POLICY_OPTIONS, null, 'unknown — pick one')
      })}
    {field({
        name: 'max_retries',
        label: 'Max retries',
        hint: 'Retries before a Unit needs you (whole number, 1 or more).',
        control: (props: RepoControlProps) => <input {...props} ref={roundsRef} className="fc-input" type="number" min={1} step={1} inputMode="numeric" />
      })}
  </div>
}

// Older backends never send the CI pre-gate keys: the field is omitted rather than shown as unknown.
function ciPreGateField(field: RepoFieldRenderer, select: RepoSelectFactory, hint: ReactNode, defaults: RepoDefaults) {
  return field({
    name: 'gate_verify_on_ci',
    label: 'CI pre-gate',
    hint,
    control: select(CI_PREGATE_OPTIONS, `Inherit (${resolveGateVerifyOnCi({}, defaults).effective || 'unknown'})`)
  })
}

interface RepoEdHints {
  provider: ReactNode
  rigor: ReactNode
  ci: ReactNode | null
}

function repoEdDesignRow(field: RepoFieldRenderer, select: RepoSelectFactory, hints: RepoEdHints, defaults: RepoDefaults) {
  return <div key="r2" className={`fc-ed-row fc-ed-row--${hints.ci != null ? 4 : 3}`} data-row="verify">
    {field({
        name: 'design_provider',
        label: 'Design provider',
        hint: hints.provider,
        control: select(DESIGN_PROVIDER_OPTIONS, `Inherit (${defaults?.design_provider || 'hermes'})`)
      })}
    {field({
        name: 'design_approval',
        label: 'Design approval',
        hint: 'ask pauses for your approval before build.',
        control: select(DESIGN_APPROVAL_OPTIONS, `Inherit (${defaults?.design_approval || 'ask'})`)
      })}
    {field({
        name: 'default_rigor',
        label: 'Rigor',
        hint: hints.rigor,
        control: rigorSelect(defaults)
      })}
    {hints.ci != null ? ciPreGateField(field, select, hints.ci, defaults) : null}
  </div>
}

function repoEdRebuildRow(field: RepoFieldRenderer, rebuildRef: RefObject<HTMLInputElement | null>) {
  return <div key="r3" className="fc-ed-row fc-ed-row--1" data-row="rebuild">
    {field({
        name: 'generated_rebuild_command',
        label: 'Generated rebuild command',
        hint: 'Regenerates generated files on restack. Runs as an argv without a shell (quote arguments with spaces); leave empty to clear.',
        control: (props: RepoControlProps) => <input {...props} ref={rebuildRef} className="fc-input fc-mono" type="text" placeholder="bun run build:desktop" spellCheck={false} autoComplete="off" />
      })}
  </div>
}

interface RepoEdFootProps {
  saving: boolean
  count: number
  errorCount: number
  apiError: RepoSaveError | null
  status: { msg: ReactNode; msgClass: string }
  onCancel: () => void
  onReset: () => void
}

function RepoEdFoot({ saving, count, errorCount, apiError, status, onCancel, onReset }: RepoEdFootProps) {
  return <div className="fc-ed-foot">
    <div className={status.msgClass} aria-live="polite">{status.msg}</div>
    <button type="button" className="fc-btn" data-action="cancel-edit" disabled={saving} onClick={onCancel}>
      {'Cancel'}
    </button>
    <button type="button" className="fc-btn" data-action="reset-edit" disabled={saving || (count === 0 && errorCount === 0)} onClick={onReset}>
      {'Discard edits'}
    </button>
    <button type="submit" className="fc-btn fc-btn--primary" data-action="save-repo" disabled={saving || count === 0}>
      {saving
            ? [<span key="spin" className="fc-spin" aria-hidden="true" />, 'Saving…']
            : [apiError ? 'Retry save' : 'Save changes']}
    </button>
  </div>
}

interface RepoEditorProps {
  ctx: PluginContext
  repo: Repo
  defaults: RepoDefaults
  reposQ: UseQueryResult<ReposPayload>
  editorId: string
  saving: boolean
  setSaving: (saving: boolean) => void
  onClose: () => void
  onSaved: () => void
}

export function RepoEditor({ ctx, repo, defaults, reposQ, editorId, saving, setSaving, onClose, onSaved }: RepoEditorProps) {
  const queryClient = useQueryClient()
  // Explicit per-field edits: { [field]: userValue } only for fields the user changed.
  // Untouched fields always show the live (possibly refreshed) repo value and are never
  // PATCHed; edited fields keep the user's value across background refreshes.
  const [edits, setEdits] = useState<Partial<RepoDraft>>({})
  const live = seedRepoDraft(repo, defaults)
  const draft = { ...live, ...edits }
  const [errors, setErrors] = useState<RepoDraftErrors>({})
  const [apiError, setApiError] = useState<RepoSaveError | null>(null)
  const branchRef = useRef<HTMLInputElement>(null)
  const roundsRef = useRef<HTMLInputElement>(null)
  const rebuildRef = useRef<HTMLInputElement>(null)
  // Single-flight PATCH: `saving` only lands on the next render, so a double submit checks this ref.
  const inflightRef = useRef(false)
  const locked = () => saving || inflightRef.current

  // Focus moves to the Default branch input when the editor opens.
  useEffect(() => {
    branchRef.current?.focus?.()
  }, [])

  const changes = repoDraftChanges(edits, repo, defaults)
  const count = Object.keys(changes).length
  const errorCount = Object.keys(errors).length
  const fid = (name: string) => `${editorId}-${name}`

  const setField = (name: RepoField, value: string) => {
    setEdits(prev => {
      const next: Partial<RepoDraft> = { ...prev }
      // Choosing the current live value drops the edit (field tracks live again).
      if (value === live[name]) delete next[name]
      else next[name] = value
      return next
    })
    // Live re-validation only for fields already flagged (each rule is per-field).
    setErrors(prev => {
      if (!prev[name]) return prev
      const fresh = validateRepoDraft({ default_branch: 'main', max_retries: 1, [name]: value })[name]
      const next: RepoDraftErrors = { ...prev }
      if (fresh) next[name] = fresh
      else delete next[name]
      return next
    })
  }

  const cancel = () => {
    if (locked()) return
    onClose()
  }

  const reset = () => {
    if (locked()) return
    setEdits({})
    setErrors({})
    setApiError(null)
  }

  // Validation gate: flags every invalid field (and focuses the first) or clears stale flags.
  const acceptDraft = () => {
    const found = validateRepoDraft(draft)
    if (Object.keys(found).length) {
      setErrors(found)
      setApiError(null)
      focusFirstInvalid(found, { branch: branchRef, rounds: roundsRef, rebuild: rebuildRef })
      return false
    }
    setErrors({})
    return true
  }

  const submit = async (e: FormEvent<HTMLFormElement>) => {
    e?.preventDefault?.()
    if (locked()) return
    if (!acceptDraft()) return
    if (!count) return
    inflightRef.current = true
    setApiError(null)
    setSaving(true)
    try {
      await ctx.rest<unknown>('/repos/' + encodeURIComponent(repo.slug), { method: 'PATCH', body: { ...changes, confirmed: true } })
    } catch (err) {
      setApiError(describeSaveError(err))
      setSaving(false)
      return
    } finally {
      inflightRef.current = false
    }
    refreshRepos(queryClient, reposQ)
    host.notify({ kind: 'info', message: 'Saved settings for ' + (repo.repo || repo.slug) })
    onSaved()
  }

  const field = ({ name, label, hint, control }: RepoFieldSpec) => {
    const err = errors[name]
    const describedBy = err ? fid(`${name}-e`) : fid(`${name}-h`)
    return <div key={name} className="fc-field" data-field={name}>
      <label htmlFor={fid(name)}>{label}</label>
      {control({
          id: fid(name),
          name,
          'aria-invalid': err ? 'true' : undefined,
          'aria-describedby': describedBy,
          value: draft[name] ?? '',
          onChange: (ev: ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setField(name, ev?.target?.value ?? '')
        })}
      {err
          ? <span className="fc-field-err" id={fid(`${name}-e`)}>{err}</span>
          : <span className="fc-field-hint" id={fid(`${name}-h`)}>{hint}</span>}
    </div>
  }
  // `unknownLabel` adds a disabled '' option only while the value is '' so real DOM
  // <select> shows it instead of falling back to the first option (selectedIndex 0).
  const select: RepoSelectFactory = (options, inheritLabel, unknownLabel) => (props: RepoControlProps) => <select {...props} className="fc-input">
    {[
      inheritLabel ? <option key="__inherit" value="">{inheritLabel}</option> : null,
      unknownLabel && props.value === '' ? <option key="__unknown" value="" disabled={true}>{unknownLabel}</option> : null,
      ...[...new Set([...options, ...(props.value && !options.includes(props.value) ? [props.value] : [])])]
        .map(o => <option key={o} value={o}>{o}</option>)
    ]}
  </select>

  const status = repoEdMessage(saving, apiError, errorCount, Object.keys(changes))
  const hints: RepoEdHints = {
    provider: providerHint(draft, defaults),
    rigor: rigorFieldHint(draft, defaults),
    ci: hasCiPreGate(repo, defaults) ? ciPreGateHint(draft, repo, defaults) : null
  }
  const label = repo.repo || repo.slug
  return <RepoPanel slug={repo.slug} panel="editor">
    <form className="fc-ed" id={editorId} aria-label={`Edit settings for ${label}`} aria-busy={saving ? 'true' : undefined} noValidate={true} onSubmit={submit} onKeyDown={(e: KeyboardEvent<HTMLFormElement>) => {
        if (e?.key === 'Escape' && !locked()) {
          e.preventDefault?.()
          e.stopPropagation?.()
          cancel()
        }
      }}>
      <RepoPanelHead kind="Edit settings" label={label} forge={repoForgeText(repo)} />
      <fieldset className="fc-ed-grid" disabled={saving}>
        {repoEdPolicyRow(field, select, { methodHint: mergeMethodHint(draft, repo, defaults), inheritMethod: inheritedMergeMethod(repo, defaults), branchRef, roundsRef })}
        {repoEdDesignRow(field, select, hints, defaults)}
        {repoEdRebuildRow(field, rebuildRef)}
      </fieldset>
      <RepoEdFoot saving={saving} count={count} errorCount={errorCount} apiError={apiError} status={status} onCancel={cancel} onReset={reset} />
    </form>
  </RepoPanel>
}
