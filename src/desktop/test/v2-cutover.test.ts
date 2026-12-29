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

/** Every route literal production code may name; `method` (named in the request's own options) pins a route whose GET is
 * retired, `named` one that may be named but never requested. */
const ALLOWED: readonly { re: RegExp; method?: string; named?: true }[] = [
  { re: /^\/status$/ }, { re: /^\/v2(?:\/|$)/ }, { re: /^\/workstreams\/\{\}\/report$/ },
  { re: /^\/workstreams\/\{\}\/(?:archive|done|pause|resume)$/ }, { re: /^\/repos\/\{\}\/harness\/audit$/ },
  // GET /repos/{slug} is a retired read; only the owner PATCH may name it.
  { re: /^\/repos\/\{\}$/, method: 'PATCH' },
  // The owner's rerun of one specialist: only compared with a served action's endpoint.
  { re: /^\/specialists\/rerun$/, named: true },
  // Host navigation targets, never requested from the Factonio backend.
  { re: /^\/factonio$/, named: true }, { re: /^\/settings$/, named: true },
]

/** `/a/${x}/b?q=1` -> `/a/{}/b`. */
function routeOf(literal: string): string {
  return literal.replace(/\$\{[^}]*\}/g, '{}').replace(/[?#].*$/, '')
}

const isRetiredRead = (path: string): boolean => RETIRED_READ_RES.some(re => re.test(path))

interface RouteRef { readonly file: string; readonly route: string; readonly method: string | null; readonly requested: boolean }

interface Token { readonly kind: 'skip' | 'text' | 'id' | 'regex' | 'mark'; readonly text: string }

type Lexeme = readonly [Token['kind'], RegExp]

const LEX: readonly Lexeme[] = [
  ['skip', /\s+|\/\/.*|\/\*[^]*?\*\//y], ['text', /"(?:[^"\\\n]|\\[^])*"|'(?:[^'\\\n]|\\[^])*'/y], ['id', /[\w$\u0080-\uffff]+/y],
]
const LEX_AFTER_VALUE: readonly Lexeme[] = [...LEX, ['mark', /[^"'`\w\s]/y]]
const LEX_ELSEWHERE: readonly Lexeme[] = [...LEX, ['regex', /\/(?:[^/\\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+\/[a-z]*/y], ['mark', /[^"'`\w\s/]/y]]
/** What ends a value: a `/` after it divides, anywhere else it opens a regex. */
const VALUE_END_RE = /^(?!(?:return|typeof|case|in|of|void|throw|else|do|await|yield|const|let|var|default)$)[\w$)\]}]/
const endsValue = (t: Token | undefined): boolean => t !== undefined && (t.kind === 'text' || VALUE_END_RE.test(t.text))

const isMark = (t: Token | undefined, marks: string): boolean => t?.kind === 'mark' && marks.includes(t.text)
const nesting = (t: Token | undefined): number => Number(isMark(t, '([{')) - Number(isMark(t, ')]}'))

/** The tokens of normalized source, comments dropped. A template is one `text` token with `{}` for each interpolation,
 * whose own tokens follow at the end, each run after a `;`. Source this cannot read throws: nothing goes unseen. */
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

/** Source as tokens: `up` is the opening bracket around each token (-1 at the top), `mate` pairs each bracket with its other end. */
interface Source { readonly ts: readonly Token[]; readonly up: readonly number[]; readonly mate: ReadonlyMap<number, number> }

/** Bun's own parser settles spelling first: comments, types and quotes go, escapes are decoded, constant strings and
 * templates are joined, a `const` string is put where it is used, and `o['x']` reads `o.x`. No code is dropped. Bun does
 * that only for a `const` that opens its scope; any other is renamed where it is declared, which leaves its uses unbound
 * for `define` to fill, until none is left. A name with two values is left alone. */
function normalize(source: string, define: Record<string, string> = {}): string {
  const options = { loader: 'tsx', minify: { syntax: true }, inline: true, deadCodeElimination: false, define } as const
  let code = new Bun.Transpiler(options).transformSync(source)
  // One constant per declaration, so each can be read on its own.
  for (let was = ''; was !== code;) { was = code; code = code.replace(/^(\s*const )([\w$]+ = (?:"(?:[^"\\\n]|\\.)*"|[\w$.]+)), /gm, '$1$2;\n$1') }
  const found = [...code.matchAll(/^\s*const ([\w$]*\w) = ("(?:[^"\\\n]|\\.)*");$/gm)].map(m => [m[1] ?? '', m[2] ?? ''] as const)
  const known = Object.fromEntries(found.filter(([name, value]) => found.every(([n, v]) => n !== name || v === value)))
  const unbound = code.replace(/^(\s*const )([\w$]+)(?= = ")/gm, (all, head: string, name: string) => (Object.hasOwn(known, name) ? `${head}${name}$` : all))
  return Object.keys(known).length === 0 ? code : normalize(unbound, known)
}

function read(source: string, declaration = false): Source {
  const ts = tokensOf(declaration ? source : normalize(source))
  const up: number[] = []
  const mate = new Map<number, number>()
  const open: number[] = []
  for (const [i, t] of ts.entries()) {
    const at = nesting(t) < 0 ? open.pop() : undefined
    if (at !== undefined) mate.set(at, i).set(i, at)
    up.push(open.at(-1) ?? -1)
    if (nesting(t) > 0) open.push(i)
  }
  return { ts, up, mate }
}

interface Module { readonly rel: string; readonly declaration: boolean; readonly src: Source }

/** Every production module. A declaration file is read as written: it has no code to normalize. */
async function* productionSources(): AsyncGenerator<Module> {
  for (const rel of new Bun.Glob('**/*.{ts,tsx}').scanSync({ cwd: SRC })) {
    const declaration = rel.endsWith('.d.ts')
    if (isProduction(rel)) yield { rel, declaration, src: read(await Bun.file(`${SRC}/${rel}`).text(), declaration) }
  }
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

const isAccessor = (t: Token | undefined): boolean => t !== undefined && /^(?:get|set|async)$/.test(t.text)

/** The name of the property starting at token `k`, after any `get`, `set` or `async`; null for a spread or a key only known when it runs. */
function propName(ts: readonly Token[], k: number): string | null {
  const at = isAccessor(ts[k]) && !isMark(ts[k + 1], ':,}(') ? k + 1 : k
  const key = ts[shape(ts, at, 3) === '[s]' ? at + 1 : at]
  return key === undefined || isMark(key, '.[*') ? null : key.text
}

/** The `method` in the own options of the `rest(<literal>, { … })` call whose path is token `i`; null for any other use of the
 * literal, no method (a GET) or one this cannot read (spread over, an unknown key after it, an accessor, not a literal). */
function methodOf(ts: readonly Token[], i: number): string | null {
  if (ts[i - 2]?.text !== 'rest' || shape(ts, i - 1, 4) !== '(s,{') return null
  const { starts, end } = ownProps(ts, i + 2)
  if (!/^,?\)/.test(shape(ts, end, 2))) return null
  // The last property that can set `method` decides.
  const at = starts.findLast(k => [null, 'method'].includes(propName(ts, k)))
  const value = at === undefined ? null : /^(?:\[s\]|[is]):(?=s[,}])/.exec(shape(ts, at, 6))
  return at === undefined || value === null ? null : ts[at + value[0].length]?.text ?? null
}

/** Whether token `i` stands in the path argument of a `rest(…)` or `rest?.(…)` call. */
function inRestPath({ ts, up }: Source, i: number): boolean {
  for (let k = i, at = up[i] ?? -1; at >= 0; k = at, at = up[at] ?? -1) {
    if (isMark(ts[at], '(') && ts[isMark(ts[at - 1], '.') ? at - 3 : at - 1]?.text === 'rest') return !ts.slice(at + 1, k).some((t, n) => isMark(t, ',') && up[at + 1 + n] === at)
  }
  return false
}

/** Whether the string at token `i` is requested: in a `rest(…)` path itself, or through the name it is assigned to. */
const isRequested = (src: Source, i: number): boolean =>
  inRestPath(src, i) || (isMark(src.ts[i - 1], '=') && src.ts.some((t, k) => t.kind === 'id' && t.text === src.ts[i - 2]?.text && inRestPath(src, k)))

/** Route literals, wherever they stand, each with the `method` of its own request. */
const refsIn = (file: string, src: Source): RouteRef[] =>
  src.ts.flatMap((t, i) => (t.kind === 'text' && /^\/[A-Za-z]/.test(t.text) ? [{ file, route: routeOf(t.text), method: methodOf(src.ts, i), requested: isRequested(src, i) }] : []))
const routeRefs = (file: string, source: string): RouteRef[] => refsIn(file, read(source))

const allowed = (r: RouteRef): boolean => ALLOWED.some(a => a.re.test(r.route) && (a.method === undefined || a.method === r.method) && !(a.named && r.requested))

const isProduction = (rel: string): boolean => !rel.startsWith('test/') && !/\.test\.tsx?$/.test(rel)

async function productionRefs(): Promise<RouteRef[]> {
  const refs: RouteRef[] = []
  for await (const { rel, declaration, src } of productionSources()) if (!declaration) refs.push(...refsIn(rel, src))
  return refs
}

/** A REST boundary that records each request as it was when sent. */
function recorder() {
  const calls: { path: string; opts: PluginRestOptions | undefined }[] = []
  const rest = (path: string, opts?: PluginRestOptions) => { calls.push(structuredClone({ path, opts })); return Promise.resolve({}) }
  return { calls, ctx: { rest } as unknown as PluginContext }
}

const REVIEWERS = 'specialist_reviewers'
const POLICY_DIGEST = 'expected_specialist_policy_digest'
const WRITE = 'patchSpecialistReviewers'

/** Whether the tokens from `at` assign to what precedes them: `=`, `??=`, `||=` or `&&=`, not a comparison or an arrow. */
const assigns = (ts: readonly Token[], at: number): boolean => /^(?:\?\?|\|\||&&)?=(?![=>])/.test(shape(ts, at, 4))

const STATEMENT_HEAD_RE = /^(?:if|while|for|switch|with)$/

/** Whether the `[` at token `i` reads a member of the value before it, rather than opening an array or a computed key. */
function isMemberBracket({ ts, mate }: Source, i: number): boolean {
  const prev = ts[i - 1]
  if (isMark(prev, ')')) return !STATEMENT_HEAD_RE.test(ts[(mate.get(i - 1) ?? 0) - 1]?.text ?? '')
  return !isMark(prev, '}') && endsValue(prev)
}

/** Whether `( … )` opened at token `at` holds the parameters of a function. */
function isParams({ ts, mate }: Source, at: number): boolean {
  const next = (mate.get(at) ?? at) + 1
  return shape(ts, next, 2) === '=>' || (isMark(ts[next], '{') && !STATEMENT_HEAD_RE.test(ts[at - 1]?.text ?? ''))
}

/** Whether what starts at token `i` is an element's target: not its default value, nor the key of an object pattern. */
function isTarget({ ts, up }: Source, i: number): boolean {
  const at = up[i] ?? -1
  const own = ts.slice(at + 1, i).filter((_, n) => up[at + 1 + n] === at)
  const element = own.slice(own.findLastIndex(t => isMark(t, ',')) + 1)
  return !element.some(t => isMark(t, '=')) && (!isMark(ts[at], '{') || element.some(t => isMark(t, ':.')))
}

/** Whether a `for` head gives the value from token `i` to `end` each item (`of`) or key (`in`) in turn. */
function isLooped({ ts, up }: Source, i: number, end: number): boolean {
  const at = up[i] ?? -1
  return ts[end + 1]?.text === 'of' || (ts[end + 1]?.text === 'in' && ts[at - 1]?.text === 'for' && !ts.slice(at, i).some(t => isMark(t, ';')))
}

/** Whether the value from token `i` to `end` is given one: assigned, looped over, or a target in a pattern that is. */
function isGiven(src: Source, i: number, end: number): boolean {
  const { ts, up } = src
  const at = up[i] ?? -1
  if (assigns(ts, end + 1) || isLooped(src, i, end)) return true
  return isMark(ts[at], '[{') && isMark(ts[end + 1], ',]}') && isTarget(src, i) && isPattern(src, at)
}

/** Whether the `[` or `{` at token `i` opens a destructuring pattern (its keys are read) rather than a literal (they are written). */
function isPattern(src: Source, i: number): boolean {
  const { ts, up, mate } = src
  if (isMark(ts[i], '[') && isMemberBracket(src, i)) return false
  const at = up[i] ?? -1
  return isGiven(src, i, mate.get(i) ?? i) || (isMark(ts[at], '(') && isParams(src, at) && isTarget(src, i))
}

/** Whether the name at token `i` is a property written: a literal's key, shorthand or accessor. A plain `x = …` counts
 * too: it may be a class field. */
function isWrittenName(src: Source, i: number): boolean {
  const { ts, up } = src
  if (isAccessor(ts[i - 1])) return isMark(ts[i + 1], '(')
  if (!isMark(ts[i - 1], '{,;}')) return false
  if (isMark(ts[i + 1], ':,}') || assigns(ts, i + 1)) return !isPattern(src, up[i] ?? -1)
  return isMark(ts[i + 1], '(') && isParams(src, i + 1)
}

/** Whether token `i` names a property that is written: `{ x: … }`, `{ x }`, `{ ['x']: … }`, or `o.x` / `o['x']` wherever it is given a value. */
function isWrittenKey(src: Source, i: number): boolean {
  const { ts, up } = src
  if (isMark(ts[i - 1], '[') && isMark(ts[i + 1], ']')) {
    if (isMemberBracket(src, i - 1)) return isGiven(src, i - 1, i + 1)
    return isMark(ts[i + 2], ':(') && !isPattern(src, up[i - 1] ?? -1)
  }
  if (ts[i]?.kind !== 'id') return false
  return isMark(ts[i - 1], '.') && !isMark(ts[i - 2], '.') ? isGiven(src, i, i) : isWrittenName(src, i)
}

/** The names bound to the policy field's name as a string, such as `const FIELD = 'specialist_reviewers'`. */
const fieldNames = ({ ts }: Source): string[] => ts.flatMap((t, i) => (t.text === REVIEWERS && t.kind === 'text' && shape(ts, i - 2, 2) === 'i=' ? [ts[i - 2]?.text ?? ''] : []))

/** The tokens that write a specialist policy field: the digest anywhere, the list as a written key, also through one of `names`. */
function policyWrites(src: Source, names: ReadonlySet<string>): number[] {
  const isList = (i: number) => src.ts[i]?.text === REVIEWERS || (names.has(src.ts[i]?.text ?? '') && isMark(src.ts[i - 1], '['))
  return [...src.ts.keys()].filter(i => src.ts[i]?.text === POLICY_DIGEST || (isList(i) && isWrittenKey(src, i)))
}

/** One top-level statement, or one item of an `export { … }` list: the names it declares or publishes, whether it exports them, and the span of its tokens. */
interface Statement { readonly names: readonly string[]; readonly exported: boolean; readonly from: number; readonly to: number }

const STATEMENT_RE = /^(?:export|import|const|let|var|function|async|class|if|for)$/

function statementsOf({ ts, up }: Source): Statement[] {
  const starts = [...ts.keys()].filter(i => up[i] === -1 && !isMark(ts[i], ';') && (i === 0 || isMark(ts[i - 1], ';') || (isMark(ts[i - 1], '}') && STATEMENT_RE.test(ts[i]?.text ?? ''))))
  return starts.flatMap((from, n) => {
    const to = starts[n + 1] ?? ts.length
    if (ts[from]?.text === 'export' && isMark(ts[from + 1], '{')) {
      const { starts: items, end } = ownProps(ts, from + 1)
      return items.map((at, k) => ({ names: [ts[(items[k + 1] ?? end) - 2]?.text ?? ''], exported: true, from: at, to: (items[k + 1] ?? end) - 1 }))
    }
    const names = [...ts.keys()].slice(from, to).filter(i => up[i] === -1 && ts[i]?.kind === 'id' && (/^(?:function|class|const|let|var)$/.test(ts[i - 1]?.text ?? '') || (isMark(ts[i - 1], ',') && isMark(ts[i + 1], '='))))
    return [{ names: names.map(i => ts[i]?.text ?? ''), exported: ts[from]?.text === 'export', from, to }]
  })
}

/** The exports of a module that write a policy field, themselves or through anything in the module they name. A
 * statement that declares nothing is listed as its own text. */
function writingExports(src: Source): string[] {
  const { ts } = src
  const writes = policyWrites(src, new Set(fieldNames(src)))
  const isUse = (i: number) => ts[i]?.kind === 'id' && !isMark(ts[i - 1], '.') && !(isMark(ts[i - 1], '{,') && isMark(ts[i + 1], ':'))
  const all = statementsOf(src)
  const writers = new Set<string>()
  const isWriter = (s: Statement) => writes.some(i => i >= s.from && i < s.to) || [...ts.keys()].slice(s.from, s.to).some(i => isUse(i) && writers.has(ts[i]?.text ?? ''))
  for (let size = -1; size < writers.size;) {
    size = writers.size
    for (const s of all) if (isWriter(s)) for (const name of s.names) writers.add(name)
  }
  const listed = (s: Statement) => (s.names.length > 0 ? s.names : [ts.slice(s.from, s.to).map(t => t.text).join(' ')])
  return all.filter(s => (s.exported || s.names.length === 0) && isWriter(s)).flatMap(listed)
}

/** `names`, and what a module's imports rename them to. */
const withAliases = ({ ts }: Source, names: readonly string[]): Set<string> =>
  new Set([...names, ...ts.flatMap((t, i) => (t.text === 'as' && names.includes(ts[i - 1]?.text ?? '') ? [ts[i + 1]?.text ?? ''] : []))])

/** The production modules other than `api/repos.ts` that name its specialist write, and those whose code writes a policy field itself. */
async function policyModules(): Promise<{ callers: string[]; writers: string[] }> {
  const others: Module[] = []
  for await (const m of productionSources()) if (m.rel !== 'api/repos.ts') others.push(m)
  const names = others.flatMap(m => fieldNames(m.src))
  const having = (pred: (m: Module) => boolean) => others.filter(pred).map(m => m.rel)
  return { callers: having(m => m.src.ts.some(t => t.text === WRITE)), writers: having(m => !m.declaration && policyWrites(m.src, withAliases(m.src, names)).length > 0) }
}

/** The drawer over three served reviewers, or no policy at all, while `/status` advertises `capabilities`; its requests and queried keys. */
function mountDrawer(capabilities: readonly string[], served = true) {
  const model = { selection: 'inherit', provider: null, model: null, reasoning_effort: null }
  const reviewers = ['sdk', 'docs', 'perf'].map(id => ({ id, name: id, role: 'required', brief: `Check ${id}.`, brief_sha256: '', model, resolved_model: { ...model, source: 'inherit' } }))
  const policy = { valid: true, error: null, policy_digest: 'pd-1', required_policy_revision: null, editable: true, edit_disabled_reason: null, reviewers }
  const ok = (data: unknown) => ({ data, isLoading: false, isError: false })
  env.hooks = new Hooks()
  env.client = makeClient()
  env.queries.length = 0
  env.queryData = { v2: o => ok(o.queryKey[2] === 'status' ? { capabilities, attention: null } : { slug: 'a/b c', specialist_policy: served ? policy : null }) }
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
    // A key or path written as a constant expression reads as what it is; a key that can still change the method does not.
    const spelled = ["ctx['rest'](`/repos/${s}`, { ['method']: 'PATCH', ['body']: {} })", "const M = 'PATCH'; ctx.rest(`/${'repos'}/${s}`, { ['meth' + 'od']: M, body: {} })"]
    expect(spelled.map(methods)).toEqual([['PATCH'], ['PATCH']])
    const unsure = ["{ method: 'PATCH', get ['method']() { return 'GET' } }", "{ method: 'PATCH', get method() { return 'GET' } }", "{ method: 'PATCH', [key]: 'GET' }", "{ method: 'PATCH', ['method']: verb }"]
    expect(unsure.map(o => methods(`ctx.rest(\`/repos/\${s}\`, ${o})`))).toEqual(unsure.map(() => [null]))
    const refused = (source: string) => routeRefs('x.ts', source).filter(ref => !allowed(ref)).map(ref => ref.route)
    expect(["ctx.rest('/' + 'cards')", "ctx.rest('/status' + 'es')", "ctx.rest(`/${'tr'}ail/audit`)", "ctx.rest('/\\x63ards')"].map(refused)).toEqual([['/cards'], ['/statuses'], ['/trail/audit'], ['/cards']])
    // A route the host navigates to, or an endpoint only compared, may be named but not requested.
    const named = ['/factonio', '/settings', '/specialists/rerun']
    expect(named.map(route => refused(`go('${route}'); a.endpoint === '${route}'`))).toEqual(named.map(() => []))
    expect(named.map(route => refused(`ctx.rest('${route}?x=1', { method: 'POST' })`))).toEqual(named.map(route => [route]))
    expect(["run(); const to = '/settings'; ctx.rest(to)", "ctx.rest?.('/settings')"].map(refused)).toEqual([['/settings'], ['/settings']])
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
    const { callers, writers } = await policyModules()
    expect(callers).toEqual(['views/repos/ReviewersDrawer.tsx'])
    // No other module writes a policy field, and in `api/repos.ts` only the one export leads to a write.
    expect(writers).toEqual([])
    expect(writingExports(read(await Bun.file(`${SRC}/api/repos.ts`).text()))).toEqual([WRITE])
    // Giving the field a value is a write, however it is spelled or nested; reading, comparing or unpacking it is not.
    const f = REVIEWERS
    const wrote = (source: string) => { const src = read(source); return policyWrites(src, new Set(fieldNames(src))).length > 0 }
    const writes = [
      `b = { ...p, ${f}: r }`, `b = { ...p, ['${f}']: r }`, `b.${f} = r`, `b['${f}'] = r`, `b.${f} ??= r`, `b['${f}'] ||= r`,
      `[b.${f}] = [r]`, `[b['${f}']] = [r]`, `({ r: b.${f} } = { r })`, `({ r: b['${f}'] } = { r })`, `({ a: [, { r: b.${f} = 1 }] } = r)`, `[...b.${f}] = r`, `if (r) [b.${f}] = [r]`,
      `for (b.${f} of [r]) {}`, `for ([b['${f}']] of [[r]]) {}`, `for (b.${f} in r) {}`, `run(); const k = '${f}'; b[k] = r`, `const k = '${f}'; b = { [k]: r }`,
      `b[\`specialist_\${'reviewers'}\`] = r`, `b['specialist_' + 'reviewers'] = r`, `b.specialist_\\u0072eviewers = r`, `run(); const k = '${f}', j = k; b[j] = r`, `run(); const a = 'specialist_'; const k = \`\${a}reviewers\`; b[k] = r`, `({ a = { ${f}: r } } = b)`, `b = { get ${f}() { return r } }`, `send({ ${f} })`,
    ]
    expect(writes.filter(code => !wrote(code))).toEqual([])
    const reads = [
      `r = b.${f}`, `r = b?.['${f}']`, `b.${f} === r`, `b['${f}'] == r`, `b.${f} !== r`, `b.${f} ?? r`, `r = b ? b['${f}'] : b.${f}`, `has(b, '${f}')`,
      `const { ${f} } = b`, `const { a: { ${f}: v = 1 } } = b`, `({ ${f}: r } = b)`, `for (const { ${f} } of b) r(${f})`, `f = ({ ${f} }) => ${f}`, `[r = b.${f}] = []`, `({ [b.${f}]: r } = b)`, `x[b.${f}] = r`,
      `r = [b.${f}]`, `run(); const k = '${f}'; r = b[k]`, `r = '${f}' // b.${f} = r`,
    ]
    expect(reads.filter(wrote)).toEqual([])
    const sends = `const send = (l) => ctx.rest('/x', { body: { ${f}: l } }); export const ${WRITE} = (l) => send(l);`
    const exported = ['export const LIMIT = 8', `export const other = (p) => p.list ? ${WRITE}(p.list) : null`, 'export function other(p) { if (p.list) return send(p.list) }', `export { LIMIT, ${WRITE} as other }`, `export const count = (p) => p.${f}.length`]
    expect(exported.map(code => writingExports(read(`${sends} ${code}`)))).toEqual([[WRITE], [WRITE, 'other'], [WRITE, 'other'], [WRITE, 'other'], [WRITE]])
    // Each send is one request with the list as given; the expectation shares no value with the call.
    for (const digest of ['pd-1', null]) {
      const { calls, ctx } = recorder()
      await repos.patchSpecialistReviewers(ctx, 'a/b c', [{ id: 'b' }, { id: 'a' }, { id: 'c' }], digest)
      expect(calls).toEqual([{ path: '/repos/a%2Fb%20c', opts: { method: 'PATCH', body: { specialist_reviewers: [{ id: 'b' }, { id: 'a' }, { id: 'c' }], expected_specialist_policy_digest: digest, confirmed: true } } }])
    }
    // Without the capability the drawer neither reads, edits nor writes, whatever else is served, a policy or not; with it
    // but no policy it reads and says so; with it alone it saves once.
    expect(CAPABILITY).toBe(REVIEWERS)
    const unsupported = (capabilities: readonly string[], served: boolean) => {
      const d = mountDrawer(capabilities, served)
      return [get(d.render(), byAttr('data-state', 'unsupported')).props['data-missing'], find(d.render(), n => n.type === 'form'), d.reads() > 0, d.calls]
    }
    for (const served of [true, false]) {
      expect(unsupported([], served)).toEqual([REVIEWERS, null, false, []])
      expect(unsupported(['v2_repos', 'v2_policy', 'v2_inbox', 'rerun_specialist', 'specialist'], served)).toEqual([REVIEWERS, null, false, []])
    }
    expect(unsupported([REVIEWERS], false)).toEqual([REVIEWERS, null, true, []])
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
