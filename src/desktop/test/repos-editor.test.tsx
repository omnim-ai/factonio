// The v1 repository draft helpers (`pure/repos.ts`, `pure/rebuildCmd.ts`, `pure/repoCells.ts`) and the Decision
// Trail publish rows. The Repositories & policy surface itself is covered by v2-repos.test.tsx.
import { afterEach, describe, expect, test } from 'bun:test'
import type { HostNode, QueryResult } from './harness'
import { env, find, findAll, get, mountPage, must, normText } from './harness'
import { formatRebuildCommand, parseRebuildCommand } from '../pure/rebuildCmd'
import { rebuildCommandView } from '../pure/repoCells'
import { describeSaveError, repoDraftChanges, seedRepoDraft, validateRepoDraft } from '../pure/repos'
import type { LooseRepoDraft, Repo, RepoDefaults } from '../types/domain'

type Rec = Record<string, unknown>

// --- fixtures ------------------------------------------------------------------------------------

const REPO_DEFAULTS: Rec = { merge_policy: 'auto', publish_policy: 'ask', max_retries: 3, design_provider: 'hermes', design_approval: 'ask' }
const R0: Rec = { slug: 'tozes-factonio', repo: 'tozes/factonio', forge: 'github', host: null, url: 'https://github.com/tozes/factonio', path: '/home/tozes/dev/factonio', default_branch: 'main', merge_policy: 'auto', publish_policy: 'auto', max_retries: 3, design_provider: null, design_approval: null, effective_design_provider: 'hermes', effective_design_approval: 'ask', resolved_design_provider: 'hermes', has_required_checks: false, models: {}, generated_rebuild_command: null }
const R1: Rec = { slug: 'acme-web-dashboard', repo: 'acme/web-dashboard', forge: 'github', host: null, url: 'https://github.com/acme/web-dashboard', path: '/home/tozes/workspace/projects/acme-web-dashboard', default_branch: 'develop', merge_policy: 'ask', publish_policy: 'ask', max_retries: 5, design_provider: 'hermes', design_approval: 'auto', effective_design_provider: 'hermes', effective_design_approval: 'auto', resolved_design_provider: 'hermes', has_required_checks: true, models: {}, generated_rebuild_command: ['bun', 'run', 'build:desktop'] }
const R2: Rec = { slug: 'acme-cli-tools', repo: 'acme/cli-tools', forge: 'github', host: null, url: 'https://github.com/acme/cli-tools', path: '/home/tozes/workspace/acme-cli-tools', default_branch: 'release/v2', merge_policy: 'auto', publish_policy: 'auto', max_retries: 2, design_provider: 'off', design_approval: null, effective_design_provider: 'off', effective_design_approval: 'ask', resolved_design_provider: 'off', has_required_checks: false, models: {} }

const RG0: Rec = { ...R0, default_rigor: null, effective_default_rigor: 'standard' }
const RG1: Rec = { ...R1, default_rigor: 'high', effective_default_rigor: 'high' }

const WHOLE = 'Must be a whole number, 1 or more.'
const RANGE = 'Must be 9007199254740991 or less.'

const asRepo = (r: Rec) => r as Partial<Repo>
const asDefaults = (d: Rec) => d as RepoDefaults
const asDraft = (d: Rec) => d as LooseRepoDraft

afterEach(() => {
  env.queryData = {}
  env.notifications.length = 0
})

const clsOf = (n: HostNode): string => String(n.props['className'] ?? '')
const hasC = (c: string) => (n: HostNode): boolean => clsOf(n).split(/\s+/).includes(c)
const isNode = (v: unknown): v is HostNode => typeof v === 'object' && v !== null && 'props' in v
const pv = (n: HostNode | null, k: string): unknown => n?.props[k] ?? null

// --- pure contracts (exact SMOKE case tables) ------------------------------------------------------

describe('repository draft helpers (SMOKE case tables)', () => {
  const branchMsg = (b: unknown) => validateRepoDraft({ default_branch: b, max_retries: '3' }).default_branch ?? null
  const roundsMsg = (n: unknown) => validateRepoDraft({ default_branch: 'main', max_retries: n }).max_retries ?? null
  const keys = (b: unknown, n: unknown) => Object.keys(validateRepoDraft({ default_branch: b, max_retries: n }))

  test('validateRepoDraft: valid drafts, branch messages and whole-number rounds', () => {
    expect([['main', '3'], ['  feature/x  ', ' 2 '], ['release/v2', 1], ['a.b', '10'], ['x', 99]].map(([b, n]) => keys(b, n))).toEqual([[], [], [], [], []])
    const branch = { empty: '', blank: '   ', null: null, space: 'feat x', tab: 'feat\tx', dots: 'feature..bad', dash: '-main', ctrl: 'ma\u0001in', del: 'ma\u007fin' }
    expect(Object.fromEntries(Object.entries(branch).map(([k, b]) => [k, branchMsg(b)]))).toEqual({
      empty: 'Branch is required.', blank: 'Branch is required.', null: 'Branch is required.',
      space: 'Branch can’t contain spaces.', tab: 'Branch can’t contain spaces.', dots: 'Branch can’t contain “..”.',
      dash: 'Branch can’t start with “-”.', ctrl: 'Branch has invalid characters.', del: 'Branch has invalid characters.',
    })
    for (const n of ['0', '-1', '1.5', 2.5, 0, 'abc', '', null, true, '+3', '1e2', Infinity, NaN, '000']) expect([n, roundsMsg(n)]).toEqual([n, WHOLE])
  })

  test('validateRepoDraft rejects unsafe max_retries and accepts MAX_SAFE_INTEGER', () => {
    for (const n of ['9007199254740992', '9007199254740993', '9'.repeat(309), 9007199254740992, 1e300]) expect([n, roundsMsg(n)]).toEqual([n, RANGE])
    for (const n of ['9007199254740991', Number.MAX_SAFE_INTEGER, '0009007199254740991', '007']) expect(keys('main', n)).toEqual([])
  })

  test('repoDraftChanges sends only explicit edits against the live repo', () => {
    const live = asRepo({ ...R0, merge_policy: 'ask', design_provider: 'hermes' })
    expect(repoDraftChanges({ default_branch: 'user-feature' }, live, null)).toEqual({ default_branch: 'user-feature' })
    expect(repoDraftChanges({ merge_policy: 'auto', design_provider: '' }, live, null)).toEqual({ merge_policy: 'auto', design_provider: null })
    expect(repoDraftChanges({ merge_policy: 'ask', design_provider: 'hermes', default_branch: ' main ', max_retries: '003' }, live, null)).toEqual({})
    expect(repoDraftChanges({}, live, null)).toEqual({})
    // Trimmed branch equal to the original is not a change; "" -> null; rounds -> Number.
    expect(repoDraftChanges({ default_branch: ' main ', merge_policy: 'ask', max_retries: '7', design_provider: '', design_approval: 'auto' }, asRepo(R1), null))
      .toEqual({ default_branch: 'main', max_retries: 7, design_provider: null })
  })

  test('describeSaveError parses IPC, plain, pydantic, bodiless and network errors', () => {
    expect(describeSaveError(new Error('Error invoking remote method \'hermes:api\': Error: 422: {"detail":"max_retries must be >= 1"}'))).toEqual({ status: 422, detail: 'max_retries must be >= 1' })
    expect(describeSaveError(new Error('404: {"detail":"Repository \'x\' is not registered."}'))).toEqual({ status: 404, detail: 'Repository \'x\' is not registered.' })
    expect(describeSaveError(new Error('422: {"detail":[{"msg":"field required"},{"msg":"bad"}]}'))).toEqual({ status: 422, detail: 'field required; bad' })
    expect(describeSaveError(Object.assign(new Error('boom'), { statusCode: 500 }))).toEqual({ status: 500, detail: 'HTTP 500' })
    expect(describeSaveError(new Error('fetch failed: connect ECONNREFUSED 127.0.0.1:9119')).status).toBeNull()
  })

  test('rebuild command parse / format / view', () => {
    const parsed = ['bun run build:desktop', 'make --flag="a b"', "echo 'it'\\''s'", '   ', 'make "x', 'make \\', 'make ""', '-x', 'make a\u0001b'].map(t => parseRebuildCommand(t))
    expect(parsed).toEqual([
      { ok: true, argv: ['bun', 'run', 'build:desktop'] }, { ok: true, argv: ['make', '--flag=a b'] }, { ok: true, argv: ['echo', "it's"] },
      { ok: true, argv: null }, { ok: false, error: 'Unclosed double quote.' }, { ok: false, error: 'Trailing backslash.' },
      { ok: false, error: 'Arguments can’t be blank.' }, { ok: false, error: 'The program can’t start with “-”.' }, { ok: false, error: 'Command has invalid characters.' },
    ])
    expect([['bun', 'run', 'build:desktop'], ['make', 'a b'], ['echo', "it's"], null, [], ['-x'], 'bun'].map(a => formatRebuildCommand(a)))
      .toEqual(['bun run build:desktop', "make 'a b'", "echo 'it'\\''s'", '', '', '', ''])
    const views = [R1, R0, R2].map(r => rebuildCommandView(asRepo(r)))
    expect(views.map(v => v.configured)).toEqual([true, false, false])
    expect(views[0]?.text).toBe('bun run build:desktop')
  })

  test('publish policy seeds: null is unknown, omitted inherits the global default', () => {
    const { publish_policy: _omit, ...legacy } = R2
    const seed = (r: Rec, d?: Rec) => seedRepoDraft(asRepo(r), d === undefined ? undefined : asDefaults(d)).publish_policy
    expect(repoDraftChanges({ publish_policy: 'auto' }, asRepo(R1), null)).toEqual({ publish_policy: 'auto' })
    expect([seed({ ...R2, publish_policy: undefined }), seed({ ...R2, publish_policy: null })]).toEqual(['auto', ''])
    expect(repoDraftChanges({ publish_policy: 'auto' }, asRepo({ ...R2, publish_policy: null }), null)).toEqual({ publish_policy: 'auto' })
    expect({
      omittedNoDefaults: seed(legacy), omittedDefaultAsk: seed(legacy, { publish_policy: 'ask' }), omittedDefaultNull: seed(legacy, { publish_policy: null }),
      omittedDefaultBogus: seed(legacy, { publish_policy: 'bogus' }), nullWithDefaultAuto: seed({ ...R2, publish_policy: null }, { publish_policy: 'auto' }),
      bogus: seed({ ...R2, publish_policy: 'bogus' }, { publish_policy: 'auto' }), explicitAsk: seed({ ...R2, publish_policy: 'ask' }, { publish_policy: 'auto' }),
    }).toEqual({ omittedNoDefaults: 'auto', omittedDefaultAsk: 'ask', omittedDefaultNull: '', omittedDefaultBogus: '', nullWithDefaultAuto: '', bogus: '', explicitAsk: 'ask' })
    expect(repoDraftChanges({ default_branch: 'main' }, asRepo(legacy), asDefaults({ publish_policy: 'auto' }))).toEqual({ default_branch: 'main' })
  })

  test('default_rigor changes: "" -> null, equal-to-live is not sent', () => {
    expect(repoDraftChanges(asDraft({ default_rigor: 'high' }), asRepo(RG0), null)).toEqual({ default_rigor: 'high' })
    expect(repoDraftChanges(asDraft({ default_rigor: '' }), asRepo(RG1), null)).toEqual({ default_rigor: null })
    expect(repoDraftChanges(asDraft({ merge_policy: 'ask' }), asRepo(RG1), null)).toEqual({})
    expect(repoDraftChanges(asDraft({ default_rigor: 'high' }), asRepo(RG1), null)).toEqual({})
  })
})

