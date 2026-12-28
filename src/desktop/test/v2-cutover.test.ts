// UI-v2 cutover guard: production `src/desktop/**` reads state only from `GET /status`, `/v2/*` and the
// `GET /workstreams/{ws}/report` document; the retired v1 read routes and `pure/` mirror modules stay gone.
import { describe, expect, test } from 'bun:test'
import type { PluginContext, PluginRestOptions } from '@hermes/plugin-sdk'
import { Hooks, byAttr, env, expand, find, fire, get, makeClient, makeEvent, tick } from './harness'

// Host-runtime modules load only after ./harness has mocked react, the jsx-runtime and @hermes/plugin-sdk.
const { CAPABILITY, ReviewersDrawer } = await import('../views/repos/ReviewersDrawer')
const repos = await import('../api/repos')

const SRC = `${import.meta.dir}/..`

const RETIRED_PURE = [
  'workstreams', 'trail', 'sidebar', 'checks', 'panels', 'ci', 'repos', 'summaries', 'framing', 'barrier', 'cardTimers',
  'checkTimers', 'labels', 'publish', 'countersign', 'countersignRequest', 'decisions', 'vendor', 'pipeline', 'audit',
  'sidebarTrail', 'repoCells', 'rebuildCmd',
]

/** Retired v1 reads (a path with `{}` for each interpolated segment, query string dropped). */
const RETIRED_READ_RES: readonly RegExp[] = [
  /^\/cards(?:\/|$)/, /^\/workstreams$/, /^\/trail(?:\/|$)/, /^\/metrics(?:\/|$)/, /^\/models(?:\/|$)/,
  /^\/repos$/, /^\/repos\/\{\}$/, /^\/doctor(?:\/|$)/,
]

/** Every route literal production code may name; `method` (named in the request's own options) pins a route whose GET is retired. */
const ALLOWED: readonly { re: RegExp; method?: string }[] = [
  { re: /^\/status$/ }, { re: /^\/v2(?:\/|$)/ }, { re: /^\/workstreams\/\{\}\/report$/ },
  { re: /^\/workstreams\/\{\}\/(?:archive|done|pause|resume)$/ }, { re: /^\/repos\/\{\}\/harness\/audit$/ },
  // GET /repos/{slug} is a retired read; only the owner PATCH may name it.
  { re: /^\/repos\/\{\}$/, method: 'PATCH' },
  // The owner's rerun of one specialist: only compared with a served action's endpoint.
  { re: /^\/specialists\/rerun$/ },
  // Host navigation targets, never requested from the Factonio backend.
  { re: /^\/factonio$/ }, { re: /^\/settings$/ },
]

/** `/a/${x}/b?q=1` -> `/a/{}/b`. */
function routeOf(literal: string): string {
  return literal.replace(/\$\{[^}]*\}/g, '{}').replace(/[?#].*$/, '')
}

const isRetiredRead = (path: string): boolean => RETIRED_READ_RES.some(re => re.test(path))

interface RouteRef { readonly file: string; readonly route: string; readonly method: string | null }

interface Token { readonly kind: 'skip' | 'text' | 'id' | 'regex' | 'mark'; readonly text: string }

type Lexeme = readonly [Token['kind'], RegExp]

const LEX: readonly Lexeme[] = [
  ['skip', /\s+|\/\/.*|\/\*[^]*?\*\//y], ['text', /"(?:[^"\\\n]|\\[^])*"|'(?:[^'\\\n]|\\[^])*'/y], ['id', /[\w$\u0080-\uffff]+/y],
]
const LEX_AFTER_VALUE: readonly Lexeme[] = [...LEX, ['mark', /[^"'`\w\s]/y]]
const LEX_ELSEWHERE: readonly Lexeme[] = [...LEX, ['regex', /\/(?:[^/\\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+\/[a-z]*/y], ['mark', /[^"'`\w\s/]/y]]
/** What ends a value: a `/` after it divides, anywhere else it opens a regex. */
const VALUE_END_RE = /^(?!(?:return|typeof|case|in|of|void|throw|else|do|await|yield)$)[\w$)\]}]/
const endsValue = (t: Token | undefined): boolean => t !== undefined && (t.kind === 'text' || VALUE_END_RE.test(t.text))

const isMark = (t: Token | undefined, marks: string): boolean => t?.kind === 'mark' && marks.includes(t.text)
const nesting = (t: Token | undefined): number => Number(isMark(t, '([{')) - Number(isMark(t, ')]}'))

/** The tokens of transpiled source, comments dropped. A template is one `text` token with `{}` for each interpolation,
 * whose own tokens follow at the end. Source this cannot read throws: no route goes unseen. */
function tokensOf(code: string): Token[] {
  const inner: Token[] = []
  let at = 0
  const next = (prev: Token | undefined): Token => {
    if (code[at] === '`') return template()
    for (const [kind, re] of endsValue(prev) ? LEX_AFTER_VALUE : LEX_ELSEWHERE) {
      re.lastIndex = at
      const hit = re.exec(code)?.[0]
      if (hit === undefined) continue
      at += hit.length
      return { kind, text: kind === 'text' ? hit.slice(1, -1) : hit }
    }
    throw new Error(`unreadable source: ${code.slice(at, at + 40)}`)
  }
  const template = (): Token => {
    let text = ''
    for (at++; code[at] !== '`'; at++) {
      if (at >= code.length) throw new Error('unclosed template')
      if (code.startsWith('${', at)) { at += 2; inner.push({ kind: 'mark', text: ';' }, ...until('}')); text += '{}' }
      else text += code[at] === '\\' ? `\\${code[++at] ?? ''}` : code[at]
    }
    at++
    return { kind: 'text', text }
  }
  /** Tokens up to the unmatched `close`, left as the current character; to the end of the source without one. */
  const until = (close: string | null): Token[] => {
    const out: Token[] = []
    for (let depth = 0; at < code.length;) {
      if (depth === 0 && code[at] === close) return out
      const t = next(out.at(-1))
      depth += nesting(t)
      if (t.kind !== 'skip') out.push(t)
    }
    if (close !== null) throw new Error(`missing ${close}`)
    return out
  }
  const outer = until(null)
  return [...outer, ...inner]
}

/** Where each own property of the object literal opened at token `open` starts, and the token after its close. */
function ownProps(ts: readonly Token[], open: number): { starts: number[]; end: number } {
  const starts: number[] = []
  let at = open + 1
  for (let depth = 1; depth > 0 && at < ts.length; at++) {
    if (depth === 1 && isMark(ts[at - 1], '{,')) starts.push(at)
    depth += nesting(ts[at])
  }
  return { starts, end: at }
}

/** The `count` tokens from `at` as one string: `s` a string, `i` a name, number or regex, a mark itself. */
const shape = (ts: readonly Token[], at: number, count: number): string =>
  ts.slice(at, at + count).map(t => (t.kind === 'mark' ? t.text : t.kind === 'text' ? 's' : 'i')).join('')

/** The `method` in the own options of the `rest(<literal>, { … })` call whose path is token `i`; null for any other use of the
 * literal, no method (a GET) or one this cannot read (computed, spread over, not a literal). */
function methodOf(ts: readonly Token[], i: number): string | null {
  if (ts[i - 2]?.text !== 'rest' || shape(ts, i - 1, 4) !== '(s,{') return null
  const { starts, end } = ownProps(ts, i + 2)
  if (!/^,?\)/.test(shape(ts, end, 2))) return null
  // The last property that can set `method` decides: itself, a spread or a computed key.
  const at = starts.findLast(k => isMark(ts[k], '.[') || ts[k]?.text === 'method')
  return at !== undefined && /^[is]:s[,}]$/.test(shape(ts, at, 4)) ? ts[at + 2]?.text ?? null : null
}

/** Route literals in transpiled source, wherever they stand, each with the `method` of its own request. */
function routeRefs(file: string, code: string): RouteRef[] {
  const ts = tokensOf(code)
  return ts.flatMap((t, i) => (t.kind === 'text' && /^\/[A-Za-z]/.test(t.text) ? [{ file, route: routeOf(t.text), method: methodOf(ts, i) }] : []))
}

const allowed = (r: RouteRef): boolean => ALLOWED.some(a => a.re.test(r.route) && (a.method === undefined || a.method === r.method))

const isProduction = (rel: string): boolean => !rel.startsWith('test/') && !/\.test\.tsx?$/.test(rel)

const transpiler = new Bun.Transpiler({ loader: 'tsx' })

async function productionRefs(): Promise<RouteRef[]> {
  const refs: RouteRef[] = []
  for (const rel of new Bun.Glob('**/*.{ts,tsx}').scanSync({ cwd: SRC })) {
    if (!isProduction(rel) || rel.endsWith('.d.ts')) continue
    refs.push(...routeRefs(rel, transpiler.transformSync(await Bun.file(`${SRC}/${rel}`).text())))
  }
  return refs
}

/** A REST boundary that records each request. */
function recorder() {
  const calls: { path: string; opts: PluginRestOptions | undefined }[] = []
  const rest = (path: string, opts?: PluginRestOptions) => { calls.push({ path, opts }); return Promise.resolve({}) }
  return { calls, ctx: { rest } as unknown as PluginContext }
}

const REVIEWERS = 'specialist_reviewers'
const POLICY_DIGEST = 'expected_specialist_policy_digest'

/** Whether the tokens from `at` assign to what precedes them: `=`, `??=`, `||=` or `&&=`, not a comparison. */
const assigns = (ts: readonly Token[], at: number): boolean => /^(?:\?\?|\|\||&&)?=(?!=)/.test(shape(ts, at, 4))

/** Whether token `i` is a property written: `{ x: … }`, `{ x }`, `{ 'x': … }`, `{ ['x']: … }`, `o.x = …` or `o['x'] = …`.
 * Any bare name counts, so a destructured read does too. */
function isWrittenKey(ts: readonly Token[], i: number): boolean {
  if (ts[i]?.kind === 'id') return !isMark(ts[i - 1], '.') || assigns(ts, i + 1)
  if (shape(ts, i - 1, 3) !== '[s]') return /^[{,]s:/.test(shape(ts, i - 1, 3))
  return assigns(ts, i + 2) || (isMark(ts[i - 2], '{,') && isMark(ts[i + 2], ':'))
}

/** Whether token `i` writes a specialist policy field: the digest anywhere, the list as a written key. */
function writesPolicy(ts: readonly Token[], i: number): boolean {
  return ts[i]?.text === POLICY_DIGEST || (ts[i]?.text === REVIEWERS && isWrittenKey(ts, i))
}

const tokensIn = async (rel: string): Promise<Token[]> => tokensOf(transpiler.transformSync(await Bun.file(`${SRC}/${rel}`).text()))
const hasPolicyWrite = (ts: readonly Token[]): boolean => ts.some((_, i) => writesPolicy(ts, i))

/** The production modules other than `api/repos.ts` that write a specialist policy field. */
async function policyWriters(): Promise<string[]> {
  const out: string[] = []
  for (const rel of new Bun.Glob('**/*.{ts,tsx}').scanSync({ cwd: SRC })) {
    if (!isProduction(rel) || rel.endsWith('.d.ts') || rel === 'api/repos.ts') continue
    if (hasPolicyWrite(await tokensIn(rel))) out.push(rel)
  }
  return out
}

/** What an `api/repos.ts` export sends when called like the specialist write. */
async function sentBy(write: unknown, reviewers: readonly unknown[], digest: string | null) {
  const { calls, ctx } = recorder()
  await (write as typeof repos.patchSpecialistReviewers)(ctx, 'a/b c', reviewers, digest)
  return calls
}

/** The drawer over three served reviewers while `/status` advertises `capabilities`; its requests and queried keys. */
function mountDrawer(capabilities: readonly string[]) {
  const model = { selection: 'inherit', provider: null, model: null, reasoning_effort: null }
  const reviewers = ['sdk', 'docs', 'perf'].map(id => ({ id, name: id, role: 'required', brief: `Check ${id}.`, brief_sha256: '', model, resolved_model: { ...model, source: 'inherit' } }))
  const policy = { valid: true, error: null, policy_digest: 'pd-1', required_policy_revision: null, editable: true, edit_disabled_reason: null, reviewers }
  const ok = (data: unknown) => ({ data, isLoading: false, isError: false })
  env.hooks = new Hooks()
  env.client = makeClient()
  env.queries.length = 0
  env.queryData = { v2: o => ok(o.queryKey[2] === 'status' ? { capabilities, attention: null } : { slug: 'a/b c', specialist_policy: policy }) }
  const { calls, ctx } = recorder()
  const props = { ctx, slug: 'a/b c', name: 'acme', onClose: () => undefined, closeRef: { current: null } }
  return { calls, reads: () => env.queries.filter(q => q.key[2] === 'repos' && q.enabled).length, render: () => expand({ type: ReviewersDrawer, props, key: null }) }
}

describe('v1 read-route cutover', () => {
  test('every retired v1 read route is recognised; the /v2, status, report and owner write routes are not', () => {
    const retired = ['/cards', '/cards?workstream=x', '/workstreams', '/workstreams?limit=5', '/trail', '/trail/audit', '/trail/${id}', '/metrics', '/metrics/history', '/models', '/repos', '/repos/${seg(slug)}', '/doctor']
    expect(retired.filter(p => !isRetiredRead(routeOf(p)))).toEqual([])
    const kept = ['/status', '/v2/inbox', '/v2/workstreams', '/v2/trail', '/v2/trail/decisions', '/v2/refresh', '/v2/repos/${s}', '/workstreams/${ws}/report', '/workstreams/${ws}/archive', '/workstreams/${ws}/done', '/workstreams/${ws}/pause', '/workstreams/${ws}/resume', '/repos/${s}/harness/audit']
    expect(kept.filter(p => isRetiredRead(routeOf(p)))).toEqual([])
  })

  test('a GET of /repos/{slug} is caught while its PATCH passes', () => {
    const refs = routeRefs('x.ts', 'ctx.rest(`/repos/${s}`);\nctx.rest(`/repos/${s}`, { method: "PATCH" });\nctx.rest("/cards");\n')
    expect(refs.map(r => [r.route, r.method, allowed(r)])).toEqual([['/repos/{}', null, false], ['/repos/{}', 'PATCH', true], ['/cards', null, false]])
  })

  test('no production src/desktop file names a retired v1 read route or any unlisted route', async () => {
    const refs = await productionRefs()
    expect(refs.length).toBeGreaterThan(10)
    expect(refs.filter(r => isRetiredRead(r.route) && !allowed(r))).toEqual([])
    expect(refs.filter(r => !allowed(r))).toEqual([])
    // Only the request's own, readable method counts, however the call is laid out or quoted.
    const methods = (call: string) => routeRefs('x.ts', call).filter(r => r.route === '/repos/{}').map(r => r.method)
    const own = ["ctx.rest(`/repos/${s}`, {\n  body: { method: 'GET' },\n  'method': 'PATCH',\n},\n)", 'rest(`/repos/${seg({ s })}?x=1`, {...o, method: `PATCH`})']
    expect(own.map(methods)).toEqual([['PATCH'], ['PATCH']])
    const others = ["{ body: { method: 'PATCH' } }", "{ method: 'PATCH', ...o }", "{ method: write ? 'PATCH' : 'GET' }", "{ note: \"method: 'PATCH'\" }", "o), ctx.rest('/status', { method: 'PATCH' }", "o /* { method: 'PATCH' } */"]
    expect(others.map(o => methods(`ctx.rest(\`/repos/\${s}\`, ${o})`))).toEqual(others.map(() => [null]))
    expect(methods("log(`/repos/${s}`, { method: 'PATCH' })")).toEqual([null])
    // What the listed writes send: one request each, one encoded slug segment, the exact body.
    const { calls, ctx } = recorder()
    await repos.patchRepo(ctx, 'a/b c', { merge_policy: 'ask', max_retries: null })
    await repos.postHarnessAudit(ctx, 'a/b c')
    expect(calls).toEqual([
      { path: '/repos/a%2Fb%20c', opts: { method: 'PATCH', body: { merge_policy: 'ask', max_retries: null, confirmed: true } } },
      { path: '/repos/a%2Fb%20c/harness/audit', opts: { method: 'POST', body: {} } },
    ])
  })

  test('the specialist policy write is sent only from the Specialist reviewers drawer, behind the specialist_reviewers capability', async () => {
    const callers: string[] = []
    for (const rel of new Bun.Glob('**/*.{ts,tsx}').scanSync({ cwd: SRC })) {
      if (!isProduction(rel) || rel === 'api/repos.ts') continue
      if ((await Bun.file(`${SRC}/${rel}`).text()).includes('patchSpecialistReviewers')) callers.push(rel)
    }
    expect(callers).toEqual(['views/repos/ReviewersDrawer.tsx'])
    // No other module writes a policy field; `api/repos.ts` names each once, and only the one export sends them.
    expect(await policyWriters()).toEqual([])
    // Assigning the field is a write, by dot or bracket like in a literal; reading or comparing it is not.
    const f = REVIEWERS
    const writes = [`b = { ...p, ${f}: r }`, `b = { ...p, ['${f}']: r }`, `b.${f} = r`, `b['${f}'] = r`, `b.${f} ??= r`, `b['${f}'] ||= r`]
    expect(writes.filter(code => !hasPolicyWrite(tokensOf(code)))).toEqual([])
    const reads = [`r = b.${f}`, `r = b?.['${f}']`, `b.${f} === r`, `b['${f}'] == r`, `b.${f} !== r`, `b.${f} ?? r`, `r = b ? b['${f}'] : b.${f}`, `has(b, '${f}')`]
    expect(reads.filter(code => hasPolicyWrite(tokensOf(code)))).toEqual([])
    const api = await tokensIn('api/repos.ts')
    expect([REVIEWERS, POLICY_DIGEST].map(name => api.filter(t => t.text.includes(name)).length)).toEqual([1, 1])
    const list = [{ id: 'b' }, { id: 'a' }]
    const sends = await Promise.all(Object.entries(repos).map(async ([name, write]) => [name, JSON.stringify(await sentBy(write, list, 'pd-1'))] as const))
    expect(sends.filter(([, sent]) => sent.includes('specialist')).map(([name]) => name)).toEqual(['patchSpecialistReviewers'])
    for (const digest of ['pd-1', null]) {
      expect(await sentBy(repos.patchSpecialistReviewers, list, digest)).toEqual([{ path: '/repos/a%2Fb%20c', opts: { method: 'PATCH', body: { specialist_reviewers: list, expected_specialist_policy_digest: digest, confirmed: true } } }])
    }
    // Without the capability the drawer neither reads, edits nor writes, whatever else is served; with it alone, it saves once.
    expect(CAPABILITY).toBe(REVIEWERS)
    const older = mountDrawer(['v2_repos', 'v2_policy', 'v2_inbox', 'rerun_specialist'])
    expect([get(older.render(), byAttr('data-state', 'unsupported')).props['data-missing'], find(older.render(), n => n.type === 'form'), older.reads(), older.calls]).toEqual([REVIEWERS, null, 0, []])
    const drawer = mountDrawer([REVIEWERS])
    const submit = async () => { (get(drawer.render(), n => n.type === 'form', 'editor').props['onSubmit'] as (e: unknown) => void)(makeEvent()); await tick() }
    fire(find(drawer.render(), byAttr('data-action', 'remove-reviewer')))
    await submit()
    expect([drawer.reads() > 0, drawer.calls]).toEqual([true, []])
    await submit()
    const kept = ['docs', 'perf'].map(id => ({ id, name: id, role: 'required', brief: `Check ${id}.`, model: null }))
    expect(drawer.calls).toEqual([{ path: '/repos/a%2Fb%20c', opts: { method: 'PATCH', body: { specialist_reviewers: kept, expected_specialist_policy_digest: 'pd-1', confirmed: true } } }])
    env.queryData = {}
  })

  test('the retired pure/ mirror modules are gone; the harness sensitivity-probe targets remain', async () => {
    const present = await Promise.all(RETIRED_PURE.map(async m => [m, await Bun.file(`${SRC}/pure/${m}.ts`).exists()] as const))
    expect(present.filter(([, exists]) => exists).map(([m]) => m)).toEqual([])
    expect(await Bun.file(`${SRC}/pure/cards.ts`).exists()).toBe(true)
    expect(await Bun.file(`${SRC}/components/Banner.tsx`).exists()).toBe(true)
  })
})
