import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { HarnessAuditView, HarnessBadgeView, LooseRepoDraft, Repo, RepoDefaults } from '../types/domain'
import { HARNESS_ICON, ciPreGateHint, describeSaveError, formatHarnessAudit, hasMergeMethod, inheritedMergeMethod, isMergeMethod, mergeMethodHint, repoDraftChanges, resolveMergeMethod, resolvePublishPolicy, rigorHint, seedRepoDraft, summarizeHarnessBadge, validateRepoDraft } from './repos'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1109, numRuns: 100 } as const

const WHOLE = 'Must be a whole number, 1 or more.'
const RANGE = 'Must be 9007199254740991 or less.'
const STD = 'Single cross-model code check + behavior check.'
const HIGH = 'Multi-vendor panel: needs ≥2 verify models from distinct vendor families; fails closed on disagreement.'
const LOCAL = ' Local branches always skip remote CI.'
const AUTO_HIGH = 'High-rigor PRs wait for GitHub CI before AI checks run — this repository is high rigor, so its PRs wait.'
const AUTO_STD = 'High-rigor PRs wait for GitHub CI before AI checks run; this repository is standard, so automated checks run locally.'
const ALWAYS = 'Every PR waits for GitHub CI before AI checks run.'
const NEVER = 'Automated checks run locally only; GitHub CI is checked at the Merge Gate.'
const INVALID_CI = 'The global CI pre-gate setting is invalid; pick a policy for this repository.'

const branchErr = (b: unknown) => validateRepoDraft({ default_branch: b, max_retries: 1 }).default_branch
const roundsErr = (r: unknown) => validateRepoDraft({ default_branch: 'main', max_retries: r }).max_retries

describe('validateRepoDraft', () => {
  test('null / undefined / empty drafts report both fields', () => {
    const both = { default_branch: 'Branch is required.', max_retries: WHOLE }
    expect(validateRepoDraft(null)).toEqual(both)
    expect(validateRepoDraft(undefined)).toEqual(both)
    expect(validateRepoDraft({})).toEqual(both)
  })
  test('valid drafts return an empty object', () => {
    expect(validateRepoDraft({ default_branch: 'main', max_retries: 3 })).toEqual({})
    expect(validateRepoDraft({ default_branch: '  feature/x-1  ', max_retries: ' 7 ' })).toEqual({})
    expect(validateRepoDraft({ default_branch: 123, max_retries: '007' })).toEqual({})
  })
  test('branch rules in precedence order', () => {
    expect(branchErr('')).toBe('Branch is required.')
    expect(branchErr('   ')).toBe('Branch is required.')
    expect(branchErr(null)).toBe('Branch is required.')
    expect(branchErr(undefined)).toBe('Branch is required.')
    expect(branchErr('a b')).toBe('Branch can’t contain spaces.')
    expect(branchErr('a\tb')).toBe('Branch can’t contain spaces.')
    expect(branchErr('-a ..')).toBe('Branch can’t contain spaces.')
    expect(branchErr('a..b')).toBe('Branch can’t contain “..”.')
    expect(branchErr('-a..b')).toBe('Branch can’t contain “..”.')
    expect(branchErr('-a')).toBe('Branch can’t start with “-”.')
    expect(branchErr('-a\u0001')).toBe('Branch can’t start with “-”.')
    expect(branchErr('a\u0001b')).toBe('Branch has invalid characters.')
    expect(branchErr('a\u0000')).toBe('Branch has invalid characters.')
    expect(branchErr('a\u001fb')).toBe('Branch has invalid characters.')
    expect(branchErr('a\u007fb')).toBe('Branch has invalid characters.')
  })
  test('branch boundary characters that are allowed', () => {
    for (const b of ['a.b', 'a-b', 'a~b', 'a\u0080b', 'ü', '!', 'a.', '.a']) expect(branchErr(b)).toBeUndefined()
  })
  test('rebuild command: undefined, empty and valid text pass; invalid text reports the parse error', () => {
    const cmdErr = (c: unknown) => validateRepoDraft({ default_branch: 'main', max_retries: 1, generated_rebuild_command: c }).generated_rebuild_command
    for (const c of [undefined, null, '', '   ', 'bun run build:desktop', "make 'a b'"]) expect(cmdErr(c)).toBeUndefined()
    expect(cmdErr('make "x')).toBe('Unclosed double quote.')
    expect(cmdErr('-x')).toBe('The program can’t start with “-”.')
    expect(validateRepoDraft({ generated_rebuild_command: 'a ""' })).toEqual({ default_branch: 'Branch is required.', max_retries: WHOLE, generated_rebuild_command: 'Arguments can’t be blank.' })
  })
  test('numeric rounds', () => {
    expect(roundsErr(1)).toBeUndefined()
    expect(roundsErr(2)).toBeUndefined()
    expect(roundsErr(Number.MAX_SAFE_INTEGER)).toBeUndefined()
    for (const n of [0, -0, -1, 1.5, 0.5, Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY]) expect(roundsErr(n)).toBe(WHOLE)
    expect(roundsErr(Number.MAX_SAFE_INTEGER + 1)).toBe(RANGE)
    expect(roundsErr(1e20)).toBe(RANGE)
  })
  test('string rounds', () => {
    for (const s of ['1', ' 1 ', '01', '9007199254740991']) expect(roundsErr(s)).toBeUndefined()
    for (const s of ['', ' ', '0', '00', '-1', '+1', '1.0', '1e3', 'a1', '1a', '١']) expect(roundsErr(s)).toBe(WHOLE)
    expect(roundsErr('9007199254740992')).toBe(RANGE)
    expect(roundsErr('99999999999999999999')).toBe(RANGE)
  })
  test('non-number, non-string rounds', () => {
    for (const v of [null, undefined, true, false, [1], { n: 1 }, 1n]) expect(roundsErr(v)).toBe(WHOLE)
  })
  test('property: safe positive integers (number or string) are valid', () => {
    fc.assert(fc.property(fc.integer({ min: 1, max: Number.MAX_SAFE_INTEGER }), fc.boolean(), (n, asString) => {
      expect(validateRepoDraft({ default_branch: 'main', max_retries: asString ? String(n) : n })).toEqual({})
    }), FC)
  })
  test('property: alphanumeric branches are valid, adding a space never is', () => {
    fc.assert(fc.property(fc.stringMatching(/^[a-z0-9]{1,8}$/), b => {
      expect(branchErr(b)).toBeUndefined()
      expect(branchErr(`${b} ${b}`)).toBe('Branch can’t contain spaces.')
    }), FC)
  })
})

describe('resolvePublishPolicy', () => {
  test('own value wins when present', () => {
    expect(resolvePublishPolicy({ publish_policy: 'ask' }, { publish_policy: 'auto' })).toBe('ask')
    expect(resolvePublishPolicy({ publish_policy: 'auto' }, { publish_policy: 'ask' })).toBe('auto')
    expect(resolvePublishPolicy({ publish_policy: null }, { publish_policy: 'ask' })).toBe('')
    expect(resolvePublishPolicy({ publish_policy: 'AUTO' }, null)).toBe('')
    expect(resolvePublishPolicy({ publish_policy: '' }, null)).toBe('')
  })
  test('omitted own value inherits the global default', () => {
    expect(resolvePublishPolicy({}, null)).toBe('auto')
    expect(resolvePublishPolicy(null, undefined)).toBe('auto')
    expect(resolvePublishPolicy(undefined, {})).toBe('auto')
    expect(resolvePublishPolicy({}, { publish_policy: 'ask' })).toBe('ask')
    expect(resolvePublishPolicy({}, { publish_policy: 'auto' })).toBe('auto')
    expect(resolvePublishPolicy({}, { publish_policy: null })).toBe('')
    expect(resolvePublishPolicy(null, { publish_policy: 'never' })).toBe('')
  })
})

describe('seedRepoDraft', () => {
  test('empty repo seeds defaults', () => {
    expect(seedRepoDraft({}, null)).toEqual({
      default_branch: '', merge_policy: 'auto', merge_method: '', publish_policy: 'auto', max_retries: '',
      design_provider: '', design_approval: '', default_rigor: '', gate_verify_on_ci: '', generated_rebuild_command: ''
    })
  })
  test('full repo seeds string values', () => {
    const repo: Partial<Repo> = {
      default_branch: 'dev', merge_policy: 'ask', merge_method: 'rebase', publish_policy: 'ask', max_retries: 0,
      design_provider: 'figma', design_approval: 'required', default_rigor: 'high', gate_verify_on_ci: 'never',
      generated_rebuild_command: ['bun', 'run', 'build:desktop', 'a b']
    }
    expect(seedRepoDraft(repo, { publish_policy: 'auto' })).toEqual({
      default_branch: 'dev', merge_policy: 'ask', merge_method: 'rebase', publish_policy: 'ask', max_retries: '0',
      design_provider: 'figma', design_approval: 'required', default_rigor: 'high', gate_verify_on_ci: 'never',
      generated_rebuild_command: "bun run build:desktop 'a b'"
    })
  })
  test('null / empty fields', () => {
    const repo: Partial<Repo> = { default_branch: null, merge_policy: null, max_retries: null, design_provider: '', default_rigor: null }
    expect(seedRepoDraft(repo, { publish_policy: 'ask' })).toEqual({
      default_branch: '', merge_policy: 'auto', merge_method: '', publish_policy: 'ask', max_retries: '',
      design_provider: '', design_approval: '', default_rigor: '', gate_verify_on_ci: '', generated_rebuild_command: ''
    })
    expect(seedRepoDraft({ max_retries: 12 }, null).max_retries).toBe('12')
    expect(seedRepoDraft({ generated_rebuild_command: ['printf', '\ufeff'] }, null).generated_rebuild_command).toBe("printf '\ufeff'")
  })
})

describe('repoDraftChanges', () => {
  const repo: Partial<Repo> = { default_branch: 'main', merge_policy: 'auto', max_retries: 7, default_rigor: 'high', design_provider: 'figma' }
  test('no edits -> empty body', () => {
    expect(repoDraftChanges(null, repo, null)).toEqual({})
    expect(repoDraftChanges(undefined, null, undefined)).toEqual({})
    expect(repoDraftChanges({}, repo, null)).toEqual({})
  })
  test('trimmed branch equal to live value is not sent', () => {
    expect(repoDraftChanges({ default_branch: ' main ' }, repo, null)).toEqual({})
    expect(repoDraftChanges({ default_branch: ' dev ' }, repo, null)).toEqual({ default_branch: 'dev' })
  })
  test('rounds compared numerically and sent as numbers', () => {
    expect(repoDraftChanges({ max_retries: '007' }, repo, null)).toEqual({})
    expect(repoDraftChanges({ max_retries: 7 }, repo, null)).toEqual({})
    expect(repoDraftChanges({ max_retries: ' 9 ' }, repo, null)).toEqual({ max_retries: 9 })
    expect(repoDraftChanges({ max_retries: '99999999999999999999' }, repo, null)).toEqual({ max_retries: 1e20 })
    expect(repoDraftChanges({ max_retries: 'abc' }, repo, null)).toEqual({ max_retries: Number.NaN })
    expect(repoDraftChanges({ max_retries: '' }, repo, null)).toEqual({ max_retries: 0 })
    expect(repoDraftChanges({ max_retries: '' }, {}, null)).toEqual({})
    expect(repoDraftChanges({ max_retries: ' 7 ' }, repo, null)).toEqual({})
    expect(repoDraftChanges({ default_branch: null, publish_policy: null }, { publish_policy: null }, null)).toEqual({})
    expect(repoDraftChanges({ max_retries: null }, {}, null)).toEqual({})
    // The PATCH body only ever carries the canonical `max_retries`, never the retired `max_fix_rounds`.
    const legacyRepo = { max_fix_rounds: 7 } as unknown as Partial<Repo>
    expect(seedRepoDraft(legacyRepo, null).max_retries).toBe('')
    expect(repoDraftChanges({ max_retries: '4' }, legacyRepo, null)).toStrictEqual({ max_retries: 4 })
    expect(repoDraftChanges({ max_fix_rounds: '4' } as unknown as LooseRepoDraft, repo, null)).toStrictEqual({})
  })
  test('overrides cleared to empty are sent as null (inherit)', () => {
    expect(repoDraftChanges({ default_rigor: '' }, repo, null)).toEqual({ default_rigor: null })
    expect(repoDraftChanges({ design_provider: '' }, repo, null)).toEqual({ design_provider: null })
    expect(repoDraftChanges({ default_rigor: 'standard' }, repo, null)).toEqual({ default_rigor: 'standard' })
    expect(repoDraftChanges({ default_rigor: 'high' }, {}, null)).toEqual({ default_rigor: 'high' })
    expect(repoDraftChanges({ default_rigor: '' }, {}, null)).toEqual({})
    expect(repoDraftChanges({ gate_verify_on_ci: 'always', design_approval: 'auto' }, {}, null)).toEqual({ gate_verify_on_ci: 'always', design_approval: 'auto' })
  })
  test('policies diff against seeded values', () => {
    expect(repoDraftChanges({ publish_policy: 'auto' }, {}, {})).toEqual({})
    expect(repoDraftChanges({ publish_policy: 'ask' }, {}, null)).toEqual({ publish_policy: 'ask' })
    expect(repoDraftChanges({ publish_policy: 'auto' }, {}, { publish_policy: 'ask' })).toEqual({ publish_policy: 'auto' })
    expect(repoDraftChanges({ merge_policy: 'auto' }, {}, null)).toEqual({})
    expect(repoDraftChanges({ merge_policy: 'ask' }, {}, null)).toEqual({ merge_policy: 'ask' })
    expect(repoDraftChanges({ merge_policy: null }, {}, null)).toEqual({ merge_policy: '' })
  })
  test('rebuild command: argv sent, cleared to null, re-spacing and untouched omitted, invalid text kept dirty', () => {
    const live: Partial<Repo> = { generated_rebuild_command: ['bun', 'run', 'build:desktop'] }
    expect(repoDraftChanges({ generated_rebuild_command: '  bun  run\tbuild:desktop ' }, live, null)).toEqual({})
    expect(repoDraftChanges({ generated_rebuild_command: "bun 'run' build:desktop" }, live, null)).toEqual({})
    expect(repoDraftChanges({}, live, null)).toEqual({})
    expect(repoDraftChanges({ generated_rebuild_command: 'bun run build' }, live, null)).toEqual({ generated_rebuild_command: ['bun', 'run', 'build'] })
    expect(repoDraftChanges({ generated_rebuild_command: 'bun run' }, live, null)).toEqual({ generated_rebuild_command: ['bun', 'run'] })
    expect(repoDraftChanges({ generated_rebuild_command: '   ' }, live, null)).toEqual({ generated_rebuild_command: null })
    expect(repoDraftChanges({ generated_rebuild_command: '\ufeff' }, live, null)).toEqual({ generated_rebuild_command: ['\ufeff'] })
    expect(repoDraftChanges({ generated_rebuild_command: '\u00a0' }, live, null)).toEqual({ generated_rebuild_command: null })
    expect(repoDraftChanges({ generated_rebuild_command: '' }, {}, null)).toEqual({})
    expect(repoDraftChanges({ generated_rebuild_command: 'make --flag="a b"' }, {}, null)).toEqual({ generated_rebuild_command: ['make', '--flag=a b'] })
    expect(repoDraftChanges({ generated_rebuild_command: 'make "x' }, live, null)).toEqual({ generated_rebuild_command: 'make "x' })
    expect(repoDraftChanges({ generated_rebuild_command: 'make "x' }, {}, null)).toEqual({ generated_rebuild_command: 'make "x' })
  })
  test('only touched fields are sent, in REPO_FIELD_ORDER', () => {
    const body = repoDraftChanges({ gate_verify_on_ci: 'never', default_branch: 'dev', max_retries: '3' }, repo, null)
    expect(Object.keys(body)).toEqual(['default_branch', 'max_retries', 'gate_verify_on_ci'])
    expect(body).toEqual({ default_branch: 'dev', max_retries: 3, gate_verify_on_ci: 'never' })
    const inherited = Object.create({ default_branch: 'dev' }) as LooseRepoDraft
    expect(repoDraftChanges(inherited, repo, null)).toEqual({})
  })
  test('property: re-submitting the seeded draft changes nothing', () => {
    const opt = <T>(a: fc.Arbitrary<T>) => fc.option(a, { nil: null })
    const repoArb = fc.record({
      default_branch: opt(fc.constantFrom('main', 'dev', ' x ')), merge_policy: opt(fc.constantFrom('auto', 'ask')),
      publish_policy: opt(fc.constantFrom('auto', 'ask', 'bad')), max_retries: opt(fc.integer({ min: 0, max: 50 })),
      default_rigor: opt(fc.constantFrom('standard', 'high', '')), gate_verify_on_ci: opt(fc.constantFrom('auto', 'never')),
      merge_method: opt(fc.constantFrom('squash', 'merge', 'rebase', 'inherit', ' Inherit ', '', 'bogus')),
      generated_rebuild_command: opt(fc.array(fc.constantFrom('bun', 'a b', "it's", '-x', ''), { maxLength: 3 }))
    }, { requiredKeys: [] })
    const defArb = fc.option(fc.record({ publish_policy: opt(fc.constantFrom('auto', 'ask')) }, { requiredKeys: [] }), { nil: null })
    fc.assert(fc.property(repoArb, defArb, (r, d) => {
      const defaults = d as RepoDefaults | null
      expect(repoDraftChanges(seedRepoDraft(r as Partial<Repo>, defaults), r as Partial<Repo>, defaults)).toEqual({})
    }), FC)
  })
})

const MM_INVALID = 'The global merge method is invalid; pick a method for this repository.'

describe('merge method', () => {
  test('isMergeMethod accepts only the three exact methods', () => {
    for (const m of ['squash', 'merge', 'rebase']) expect(isMergeMethod(m)).toBe(true)
    for (const m of ['', 'inherit', 'Squash', ' squash', 'default', null, undefined, 1, {}]) expect(isMergeMethod(m)).toBe(false)
  })
  test('resolveMergeMethod: own override wins', () => {
    expect(resolveMergeMethod({ merge_method: 'rebase', effective_merge_method: 'rebase' }, { merge_method: 'merge' })).toEqual({ value: 'rebase', inherited: false, effective: 'rebase' })
    expect(resolveMergeMethod({ merge_method: 'merge' }, null)).toEqual({ value: 'merge', inherited: false, effective: 'merge' })
  })
  test('resolveMergeMethod: inherited from effective, then defaults, then squash when omitted', () => {
    expect(resolveMergeMethod({ merge_method: null, effective_merge_method: 'merge' }, { merge_method: 'rebase' })).toEqual({ value: null, inherited: true, effective: 'merge' })
    expect(resolveMergeMethod({}, { merge_method: 'rebase' })).toEqual({ value: null, inherited: true, effective: 'rebase' })
    expect(resolveMergeMethod({}, {})).toEqual({ value: null, inherited: true, effective: 'squash' })
    expect(resolveMergeMethod(null, undefined)).toEqual({ value: null, inherited: true, effective: 'squash' })
    expect(resolveMergeMethod('x', 7)).toEqual({ value: null, inherited: true, effective: 'squash' })
  })
  test('resolveMergeMethod: explicit null / invalid fails closed to unknown', () => {
    expect(resolveMergeMethod({ effective_merge_method: null }, { merge_method: 'squash' })).toEqual({ value: null, inherited: true, effective: null })
    expect(resolveMergeMethod({}, { merge_method: null })).toEqual({ value: null, inherited: true, effective: null })
    expect(resolveMergeMethod({ merge_method: 'bogus' }, { merge_method: 'fast-forward' })).toEqual({ value: null, inherited: true, effective: null })
    expect(resolveMergeMethod({ effective_merge_method: 'Squash' }, {})).toEqual({ value: null, inherited: true, effective: null })
  })
  test('hasMergeMethod: only when the backend sends a merge method key', () => {
    expect(hasMergeMethod({}, {})).toBe(false)
    expect(hasMergeMethod(null, null)).toBe(false)
    expect(hasMergeMethod({ merge_method: null }, {})).toBe(true)
    expect(hasMergeMethod({ effective_merge_method: null }, {})).toBe(true)
    expect(hasMergeMethod({}, { merge_method: null })).toBe(true)
    expect(hasMergeMethod({ merge_policy: 'auto' }, { merge_policy: 'auto' })).toBe(false)
  })
  test('mergeMethodHint: own, inherited and invalid', () => {
    expect(mergeMethodHint({ merge_method: 'merge' }, null, null)).toBe('Merge keeps every PR commit behind a merge commit.')
    expect(mergeMethodHint({ merge_method: 'rebase' }, null, { merge_method: null })).toBe('Rebase replays each PR commit onto the base branch.')
    expect(mergeMethodHint({ merge_method: '' }, null, null)).toBe('Squash combines the PR into one commit on the base branch. (inherited)')
    expect(mergeMethodHint({}, null, { merge_method: 'rebase' })).toBe('Rebase replays each PR commit onto the base branch. (inherited)')
    expect(mergeMethodHint({ merge_method: 'bogus' }, null, { merge_method: 'merge' })).toBe('Merge keeps every PR commit behind a merge commit. (inherited)')
    expect(mergeMethodHint({ merge_method: '' }, null, { merge_method: null })).toBe(MM_INVALID)
    expect(mergeMethodHint({}, null, { merge_method: 'bogus' })).toBe(MM_INVALID)
  })
  test('inheritedMergeMethod: inheriting repo uses its effective method; an override falls back to the global default', () => {
    expect(inheritedMergeMethod({ merge_method: null, effective_merge_method: null }, { merge_method: 'squash' })).toBeNull()
    expect(inheritedMergeMethod({ effective_merge_method: null }, {})).toBeNull()
    expect(inheritedMergeMethod({ merge_method: null, effective_merge_method: 'merge' }, { merge_method: 'squash' })).toBe('merge')
    expect(inheritedMergeMethod({ merge_method: 'rebase', effective_merge_method: 'rebase' }, { merge_method: 'merge' })).toBe('merge')
    expect(inheritedMergeMethod({ merge_method: 'rebase', effective_merge_method: 'rebase' }, {})).toBe('squash')
    expect(inheritedMergeMethod({ merge_method: 'rebase' }, { merge_method: null })).toBeNull()
    expect(inheritedMergeMethod({}, {})).toBe('squash')
    expect(inheritedMergeMethod(null, { merge_method: 'rebase' })).toBe('rebase')
  })
  test('mergeMethodHint: an explicit effective_merge_method null fails closed unless the draft picks a method', () => {
    const repo = { merge_method: null, effective_merge_method: null }
    for (const defaults of [{ merge_method: 'squash' }, {}]) {
      expect(mergeMethodHint({ merge_method: '' }, repo, defaults)).toBe(MM_INVALID)
      expect(mergeMethodHint({ merge_method: 'merge' }, repo, defaults)).toBe('Merge keeps every PR commit behind a merge commit.')
    }
    expect(mergeMethodHint({ merge_method: '' }, { merge_method: 'rebase', effective_merge_method: 'rebase' }, { merge_method: 'merge' })).toBe('Merge keeps every PR commit behind a merge commit. (inherited)')
    expect(mergeMethodHint({}, { effective_merge_method: 'rebase' }, { merge_method: 'squash' })).toBe('Rebase replays each PR commit onto the base branch. (inherited)')
  })
  test('seedRepoDraft: inherit tokens seed empty, overrides verbatim', () => {
    for (const v of [null, '', 'inherit', ' INHERIT ']) expect(seedRepoDraft({ merge_method: v }, null).merge_method).toBe('')
    expect(seedRepoDraft({}, null).merge_method).toBe('')
    expect(seedRepoDraft({ merge_method: 'squash' }, null).merge_method).toBe('squash')
    expect(seedRepoDraft({ merge_method: 'odd' }, null).merge_method).toBe('odd')
  })
  test('repoDraftChanges: set, clear via inherit, untouched omitted', () => {
    for (const m of ['squash', 'merge', 'rebase']) expect(repoDraftChanges({ merge_method: m }, { merge_method: null }, null)).toEqual({ merge_method: m })
    expect(repoDraftChanges({ merge_method: '' }, { merge_method: 'rebase' }, null)).toEqual({ merge_method: 'inherit' })
    expect(repoDraftChanges({ merge_method: 'inherit' }, { merge_method: 'rebase' }, null)).toEqual({ merge_method: 'inherit' })
    expect(repoDraftChanges({ merge_method: ' Inherit ' }, { merge_method: 'merge' }, null)).toEqual({ merge_method: 'inherit' })
    expect(repoDraftChanges({ merge_method: null }, { merge_method: 'merge' }, null)).toEqual({ merge_method: 'inherit' })
    expect(repoDraftChanges({ merge_method: '' }, { merge_method: null }, null)).toEqual({})
    expect(repoDraftChanges({ merge_method: 'inherit' }, {}, null)).toEqual({})
    expect(repoDraftChanges({ merge_method: 'merge' }, { merge_method: 'merge' }, null)).toEqual({})
    expect(repoDraftChanges({ merge_method: 'rebase' }, { merge_method: 'merge' }, null)).toEqual({ merge_method: 'rebase' })
    expect(repoDraftChanges({}, { merge_method: 'merge' }, null)).toEqual({})
    expect(repoDraftChanges({ default_branch: 'dev' }, { default_branch: 'main', merge_method: 'rebase' }, null)).toEqual({ default_branch: 'dev' })
  })
  test('repoDraftChanges: merge method follows merge_policy in REPO_FIELD_ORDER', () => {
    const body = repoDraftChanges({ publish_policy: 'ask', merge_method: 'merge', merge_policy: 'ask' }, {}, null)
    expect(Object.keys(body)).toEqual(['merge_policy', 'merge_method', 'publish_policy'])
  })
  test('property: a pinned merge method edit survives any refreshed live value', () => {
    const method = fc.constantFrom('squash', 'merge', 'rebase')
    const live = fc.option(method, { nil: null })
    fc.assert(fc.property(method, live, live, (picked, before, after) => {
      const edits = picked === before ? {} : { merge_method: picked }
      const expected = picked === after ? {} : { merge_method: picked }
      expect(repoDraftChanges(edits, { merge_method: after }, null)).toEqual(picked === before ? {} : expected)
      expect(repoDraftChanges({ merge_method: '' }, { merge_method: after }, null)).toEqual(after ? { merge_method: 'inherit' } : {})
    }), FC)
  })
  test('describeSaveError surfaces a 422 merge_method refusal', () => {
    expect(describeSaveError(new Error('422: {"detail":"merge_method must be one of inherit, squash, merge, rebase"}')))
      .toEqual({ status: 422, detail: 'merge_method must be one of inherit, squash, merge, rebase' })
  })
})

describe('describeSaveError', () => {
  test('network errors have no status', () => {
    expect(describeSaveError(undefined)).toEqual({ status: null, detail: '' })
    expect(describeSaveError(null)).toEqual({ status: null, detail: '' })
    expect(describeSaveError(new Error('Failed to fetch'))).toEqual({ status: null, detail: '' })
    expect(describeSaveError({ status: 99 })).toEqual({ status: null, detail: '' })
    expect(describeSaveError({ status: 'abc' })).toEqual({ status: null, detail: '' })
    expect(describeSaveError(new Error('1500: x'))).toEqual({ status: null, detail: '' })
    expect(describeSaveError(new Error('600: x'))).toEqual({ status: null, detail: '' })
    expect(describeSaveError(new Error('099: x'))).toEqual({ status: null, detail: '' })
    expect(describeSaveError(new Error('404 x'))).toEqual({ status: null, detail: '' })
  })
  test('status sources and fallbacks', () => {
    expect(describeSaveError({ status: 404 })).toEqual({ status: 404, detail: 'HTTP 404' })
    expect(describeSaveError({ status: 100 })).toEqual({ status: 100, detail: 'HTTP 100' })
    expect(describeSaveError({ statusCode: 409, status: 500, body: 'x' })).toEqual({ status: 409, detail: 'x' })
    expect(describeSaveError({ status: '503' })).toEqual({ status: 503, detail: 'HTTP 503' })
    expect(describeSaveError({ response: { status: 500, data: '  boom ' } })).toEqual({ status: 500, detail: 'boom' })
    expect(describeSaveError({ status: 400, data: { message: 'm' } })).toEqual({ status: 400, detail: 'm' })
    expect(describeSaveError({ status: 400, body: 'b', data: 'd' })).toEqual({ status: 400, detail: 'b' })
  })
  test('status and body parsed from the message', () => {
    expect(describeSaveError(new Error('IPC error: 404: {"detail":"Not found"}'))).toEqual({ status: 404, detail: 'Not found' })
    expect(describeSaveError(new Error('500:x'))).toEqual({ status: 500, detail: 'x' })
    expect(describeSaveError(new Error('404:'))).toEqual({ status: 404, detail: 'HTTP 404' })
    expect(describeSaveError(new Error('422:  hi\nthere '))).toEqual({ status: 422, detail: 'hi\nthere' })
    expect(describeSaveError('502: Bad gateway')).toEqual({ status: 502, detail: 'Bad gateway' })
    expect(describeSaveError({ message: 'x 418: teapot' })).toEqual({ status: 418, detail: 'teapot' })
    expect(describeSaveError({ status: 100, message: '404: x' })).toEqual({ status: 100, detail: 'x' })
    expect(describeSaveError({ status: 0, body: 'b', message: '404: m' })).toEqual({ status: 404, detail: 'b' })
  })
  test('detail unwrapping', () => {
    const d = (body: unknown) => describeSaveError({ status: 422, body }).detail
    expect(d({ detail: [{ msg: 'bad' }, { loc: 1 }, { msg: '' }, 'raw', 2, null] })).toBe('bad; {"loc":1}; {"msg":""}; raw; 2; null')
    expect(d('{"detail":{"error":"conflict"}}')).toBe('conflict')
    expect(d({ detail: { message: 'nested msg' } })).toBe('nested msg')
    expect(d({ error: 'e', message: 'm' })).toBe('e')
    expect(d({ detail: { detail: { detail: 'deep' } } })).toBe('[object Object]')
    expect(d({})).toBe('HTTP 422')
    expect(d({ detail: '  padded  ' })).toBe('padded')
    expect(d({ detail: null, error: null })).toBe('HTTP 422')
    expect(d('"quoted"')).toBe('quoted')
    expect(d('  not json  ')).toBe('not json')
    expect(d(' {"detail":"x"} ')).toBe('x')
    expect(d(42)).toBe('42')
    expect(d('null')).toBe('HTTP 422')
    expect(d(['a', 'b'])).toBe('a; b')
    expect(d([])).toBe('HTTP 422')
  })
  test('property: plain text bodies are trimmed under the given status', () => {
    fc.assert(fc.property(fc.integer({ min: 100, max: 599 }), fc.stringMatching(/^x[a-z ]{0,6}$/), (status, s) => {
      expect(describeSaveError({ status, body: ` ${s} ` })).toEqual({ status, detail: s.trim() })
    }), FC)
  })
})

describe('rigorHint', () => {
  test('own vs inherited rigor', () => {
    expect(rigorHint({ default_rigor: 'high' }, null)).toBe(HIGH)
    expect(rigorHint({ default_rigor: 'standard' }, { default_rigor: 'high' })).toBe(STD)
    expect(rigorHint({}, null)).toBe(`${STD} (inherited)`)
    expect(rigorHint({ default_rigor: '' }, { default_rigor: 'high' })).toBe(`${HIGH} (inherited)`)
    expect(rigorHint({ default_rigor: 'x' }, null)).toBe('Rigor x.')
    expect(rigorHint({ default_rigor: null }, { default_rigor: 'weird' })).toBe('Rigor weird. (inherited)')
  })
})

describe('ciPreGateHint', () => {
  test('own policy', () => {
    expect(ciPreGateHint({ gate_verify_on_ci: 'always' }, null, null)).toBe(ALWAYS + LOCAL)
    expect(ciPreGateHint({ gate_verify_on_ci: 'never' }, null, null)).toBe(NEVER + LOCAL)
    expect(ciPreGateHint({ gate_verify_on_ci: 'auto', default_rigor: 'high' }, null, null)).toBe(AUTO_HIGH + LOCAL)
    expect(ciPreGateHint({ gate_verify_on_ci: 'auto' }, null, null)).toBe(AUTO_STD + LOCAL)
    expect(ciPreGateHint({ gate_verify_on_ci: 'auto', default_rigor: 'standard' }, null, { default_rigor: 'high' })).toBe(AUTO_STD + LOCAL)
    expect(ciPreGateHint({ gate_verify_on_ci: 'auto' }, null, { default_rigor: 'high' })).toBe(AUTO_HIGH + LOCAL)
  })
  test('inherited and invalid policy', () => {
    expect(ciPreGateHint({}, null, { gate_verify_on_ci: 'always' })).toBe(`${ALWAYS}${LOCAL} (inherited)`)
    expect(ciPreGateHint({ gate_verify_on_ci: 'bogus' }, null, { gate_verify_on_ci: 'never' })).toBe(`${NEVER}${LOCAL} (inherited)`)
    expect(ciPreGateHint({ gate_verify_on_ci: '' }, { gate_verify_on_ci: 'always' }, { gate_verify_on_ci: 'auto', default_rigor: 'high' })).toBe(`${AUTO_HIGH}${LOCAL} (inherited)`)
    expect(ciPreGateHint({}, null, null)).toBe(INVALID_CI)
    expect(ciPreGateHint({ gate_verify_on_ci: 'ALWAYS' }, null, { gate_verify_on_ci: 'x' })).toBe(INVALID_CI)
  })
})

const ERROR_BADGE: HarnessBadgeView = {
  state: 'error', key: 'harness', text: 'error',
  title: 'Harness manifest error\n.factonio/harness.json is malformed or uses an unsupported schema_version.\nHook counts are not trusted until it is fixed.\nRun: hermes factonio harness check',
  sr: 'Harness manifest error: .factonio/harness.json is malformed or uses an unsupported schema_version; run hermes factonio harness check.'
}
const MD_BADGE: HarnessBadgeView = { state: 'ok', key: 'harness', text: 'md only', title: 'Harness · markdown only\n.factonio/verify.md present, no harness.json hooks', sr: 'Harness markdown only: verify.md present, no hooks declared.' }
const ABSENT_BADGE: HarnessBadgeView = { state: 'absent', key: null, text: 'no harness', title: 'No .factonio/ harness in this repository.\nVerification falls back to repository defaults.', sr: 'No harness: verification falls back to repository defaults.' }
const modeOf = (mode: unknown) => summarizeHarnessBadge({ present: true, mode })?.title.split('\n')[0]

describe('summarizeHarnessBadge', () => {
  test('icon map', () => {
    expect(HARNESS_ICON).toEqual({ ok: 'shieldOk', error: 'attention', absent: 'shield' })
  })
  test('non-objects render nothing', () => {
    for (const v of [null, undefined, [], 'x', 1, true]) expect(summarizeHarnessBadge(v)).toBeNull()
  })
  test('manifest error wins, md-only, absent', () => {
    expect(summarizeHarnessBadge({ has_manifest_error: true, present: true, mode: 'verify_md_only' })).toEqual(ERROR_BADGE)
    expect(summarizeHarnessBadge({ present: true, mode: 'verify_md_only' })).toEqual(MD_BADGE)
    expect(summarizeHarnessBadge({ present: true, mode: 'markdown_only' })).toEqual(MD_BADGE)
    expect(summarizeHarnessBadge({ present: false, mode: 'markdown_only' })).toEqual(ABSENT_BADGE)
    expect(summarizeHarnessBadge({ has_manifest_error: 'true', present: 'true' })).toEqual(ABSENT_BADGE)
    expect(summarizeHarnessBadge({})).toEqual(ABSENT_BADGE)
  })
  test('present manifest with counts', () => {
    expect(summarizeHarnessBadge({ present: true, mode: 'strict', required_hooks: 2, optional_hooks: 1, frozen_visual_hooks: 1, invariant_hooks: 3, visual_diff_hooks: 2 })).toEqual({
      state: 'ok', key: 'harness', text: '3 hooks · 1 frozen',
      title: 'Harness · strict mode\n2 required + 1 optional hooks\n3 invariant · 2 visual_diff (1 frozen baseline)\nRead from .factonio/harness.json',
      sr: 'Harness strict mode: 2 required and 1 optional hooks, 3 invariant, 2 visual diff, 1 frozen.'
    })
    expect(summarizeHarnessBadge({ present: true, has_manifest_error: false })).toEqual({
      state: 'ok', key: 'harness', text: '0 hooks',
      title: 'Harness · unknown mode\n0 required + 0 optional hooks\n0 invariant · 0 visual_diff (0 frozen baselines)\nRead from .factonio/harness.json',
      sr: 'Harness unknown mode: 0 required and 0 optional hooks, 0 invariant, 0 visual diff, 0 frozen.'
    })
    expect(summarizeHarnessBadge({ present: true, required_hooks: 1, frozen_visual_hooks: 2 })?.text).toBe('1 hook · 2 frozen')
  })
  test('invalid hook counts read as 0', () => {
    for (const v of [-1, 1.5, '3', Number.NaN, Number.POSITIVE_INFINITY, Number.MAX_SAFE_INTEGER + 1, null]) {
      expect(summarizeHarnessBadge({ present: true, required_hooks: v, optional_hooks: v, frozen_visual_hooks: v })?.text).toBe('0 hooks')
    }
    expect(summarizeHarnessBadge({ present: true, required_hooks: 0, optional_hooks: Number.MAX_SAFE_INTEGER })?.text).toBe(`${Number.MAX_SAFE_INTEGER} hooks`)
  })
  test('mode must be 1-24 lowercase letters / underscores', () => {
    expect(modeOf('snake_case')).toBe('Harness · snake_case mode')
    expect(modeOf('a'.repeat(24))).toBe(`Harness · ${'a'.repeat(24)} mode`)
    for (const m of ['a'.repeat(25), '', 'Strict', 'x y', 'a1', 'strict!', '!strict', 3]) expect(modeOf(m)).toBe('Harness · unknown mode')
  })
  test('property: text counts required + optional hooks', () => {
    fc.assert(fc.property(fc.nat(20), fc.nat(20), fc.nat(3), (req, opt, frozen) => {
      const b = summarizeHarnessBadge({ present: true, required_hooks: req, optional_hooks: opt, frozen_visual_hooks: frozen })
      const n = req + opt
      expect(b?.text).toBe(`${n} ${n === 1 ? 'hook' : 'hooks'}${frozen > 0 ? ` · ${frozen} frozen` : ''}`)
    }), FC)
  })
})

const EMPTY_AUDIT: HarnessAuditView = {
  severity: 'unknown', tone: 'warn', mode: 'unknown', classification: 'unknown', classTone: 'warn',
  driftedFiles: [], staleInvariants: [], gateLoosening: [], manifestErrors: [], recommendations: [], head: null
}

describe('formatHarnessAudit', () => {
  test('unrecognised payloads never read clean', () => {
    for (const v of [null, undefined, [], 'clean', 1, {}]) expect(formatHarnessAudit(v)).toEqual(EMPTY_AUDIT)
  })
  test('severity and tone', () => {
    expect(formatHarnessAudit({ severity: 'clean' })).toEqual({ ...EMPTY_AUDIT, severity: 'clean', tone: 'ok', classification: 'clean', classTone: 'ok' })
    expect(formatHarnessAudit({ severity: 'missing', drifted: false })).toMatchObject({ severity: 'missing', tone: 'bad', classification: 'unknown', classTone: 'warn' })
    expect(formatHarnessAudit({ severity: 'stale' })).toMatchObject({ severity: 'stale', tone: 'warn' })
    expect(formatHarnessAudit({ severity: 'bogus', drifted: true })).toMatchObject({ severity: 'stale', tone: 'warn' })
    expect(formatHarnessAudit({ drifted: false })).toMatchObject({ severity: 'clean', tone: 'ok', classification: 'clean' })
    expect(formatHarnessAudit({ drifted: 'true' })).toMatchObject({ severity: 'unknown', tone: 'warn' })
    expect(formatHarnessAudit({ drifted: 0 })).toMatchObject({ severity: 'unknown' })
  })
  test('classification', () => {
    const c = (dc: unknown, severity = 'stale') => { const r = formatHarnessAudit({ severity, drift_classification: dc }); return [r.classification, r.classTone] }
    expect(c('doc_drift')).toEqual(['doc_drift', 'warn'])
    expect(c('harness_gap')).toEqual(['harness_gap', 'bad'])
    expect(c('product_regression')).toEqual(['product_regression', 'bad'])
    expect(c('clean')).toEqual(['clean', 'ok'])
    expect(c({ classification: 'clean' })).toEqual(['clean', 'ok'])
    expect(c({ classification: 'harness_gap' }, 'clean')).toEqual(['harness_gap', 'bad'])
    expect(c({ classification: 5 })).toEqual(['unknown', 'warn'])
    expect(c({ classification: 5 }, 'clean')).toEqual(['clean', 'ok'])
    expect(c(null)).toEqual(['unknown', 'warn'])
    expect(c(7)).toEqual(['unknown', 'warn'])
    expect(c(Object.assign(() => 0, { classification: 'harness_gap' }))).toEqual(['unknown', 'warn'])
    expect(c('holdout_gap')).toEqual(['unknown', 'warn'])
    expect(c('  ')).toEqual(['unknown', 'warn'])
    expect(c('weird')).toEqual(['weird', 'warn'])
    // BUG (pinned): AUDIT_CLASS_TONE is a plain object literal, so prototype keys leak through as the tone.
    expect(typeof formatHarnessAudit({ drift_classification: 'toString' }).classTone).toBe('function')
  })
  test('mode and head', () => {
    expect(formatHarnessAudit({ mode: 'strict' }).mode).toBe('strict')
    expect(formatHarnessAudit({ present: false }).mode).toBe('absent')
    expect(formatHarnessAudit({ present: false, mode: 'x' }).mode).toBe('x')
    expect(formatHarnessAudit({ present: 0 }).mode).toBe('unknown')
    expect(formatHarnessAudit({ mode: 'see holdout' }).mode).toBe('unknown')
    expect(formatHarnessAudit({ head_commit: 'abcdef1234567' }).head).toBe('abcdef1')
    expect(formatHarnessAudit({ head_commit: 'abc' }).head).toBe('abc')
    for (const h of [123, '', '  ', 'holdout1', null]) expect(formatHarnessAudit({ head_commit: h }).head).toBeNull()
  })
  test('lists: dedupe, stringify, scrub holdout, drop empties', () => {
    const r = formatHarnessAudit({
      uncovered_changed_files: ['a.ts', 'a.ts', '', null, undefined, 'holdout/x', 3, false, 0, { path: 'p' }],
      visual_baseline_changes: ['b.png', 'a.ts'],
      stale_invariants: [{ name: 'hk', changed_files: ['a', 1, 'b'] }, { name: 'hk2', changed_files: [] }, { name: 'holdout-hook', changed_files: [] }, { name: 'n' }],
      manifest_errors: [{ path: 'p', message: 'm' }, { file: 'f', name: 3, glob: 'g' }, { glob: 'g', hook: 'h' }, { hook: 'h' }, { message: 3 }],
      recommendations: 'not a list'
    })
    expect(r.driftedFiles).toEqual(['a.ts', '3', 'false', '0', 'p', 'b.png'])
    expect(r.staleInvariants).toEqual(['hk — a, b', 'hk2 — covered files changed', 'n'])
    expect(r.manifestErrors).toEqual(['m', 'f', 'g', 'h', '{"message":3}'])
    expect(r.recommendations).toEqual([])
    expect(formatHarnessAudit({ recommendations: [Symbol('s'), 5n, true] }).recommendations).toEqual(['Symbol(s)', '5', 'true'])
    expect(formatHarnessAudit({ uncovered_changed_files: 'a.ts', visual_baseline_changes: ['v'] }).driftedFiles).toEqual(['v'])
    expect(formatHarnessAudit({ uncovered_changed_files: ['u'] }).driftedFiles).toEqual(['u'])
  })
  test('unserialisable items are dropped', () => {
    const circ: Record<string, unknown> = {}
    circ.self = circ
    expect(formatHarnessAudit({ recommendations: [circ, { n: 1n }, 'keep'] }).recommendations).toEqual(['keep'])
    expect(formatHarnessAudit({ recommendations: [{ name: 1, changed_files: [] }] }).recommendations).toEqual(['{"name":1,"changed_files":[]}'])
  })
  test('gate loosening', () => {
    const g = (gate: unknown) => formatHarnessAudit({ gate_loosening: gate }).gateLoosening
    expect(g({ findings: ['f1', 'f1', 'holdout'] })).toEqual(['f1'])
    expect(g({ loosened: true })).toEqual(['A required gate was loosened since the base.'])
    expect(g({ loosened: true, findings: ['x'] })).toEqual(['x'])
    expect(g({ loosened: true, findings: ['holdout'] })).toEqual(['A required gate was loosened since the base.'])
    expect(g({ loosened: 'true' })).toEqual([])
    expect(g({ loosened: false })).toEqual([])
    expect(g('loosened')).toEqual([])
    expect(g(null)).toEqual([])
  })
  test('property: only clean severity or drifted === false reads clean', () => {
    fc.assert(fc.property(fc.anything(), fc.anything(), (severity, drifted) => {
      const r = formatHarnessAudit({ severity, drifted })
      const clean = severity === 'clean' || (!['stale', 'missing'].includes(severity as string) && drifted === false)
      expect(r.severity === 'clean').toBe(clean)
      expect(r.tone === 'ok').toBe(clean)
    }), FC)
  })
})
