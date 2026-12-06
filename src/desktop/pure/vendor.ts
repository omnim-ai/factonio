// Model vendor families: a client-side mirror of `config.infer_model_vendor` (`vocabulary.py`
// VENDOR_ALIASES / ROUTER_PROVIDERS) for gateways whose GET /cards predates the `vendor` field.
// Every displayed vendor string passes the Information Barrier; a tainted stamp fails closed.
import { barrierStr, fieldOf } from './barrier'

const FAMILIES: Readonly<Record<string, string>> = {
  anthropic: 'anthropic claude',
  openai: 'openai gpt chatgpt codex o1 o3 o4 azure',
  google: 'google gemini gemma palm',
  meta: 'meta llama',
  mistral: 'mistral mistralai mixtral codestral devstral magistral ministral pixtral',
  xai: 'xai x-ai grok',
  deepseek: 'deepseek',
  qwen: 'qwen qwq alibaba dashscope',
  moonshot: 'moonshot moonshotai kimi',
  zhipu: 'zai z-ai zhipu glm',
  cohere: 'cohere command',
  amazon: 'amazon nova',
  nous: 'nous nousresearch hermes',
  minimax: 'minimax',
  microsoft: 'microsoft phi',
  xiaomi: 'xiaomi mimo',
  tencent: 'tencent hunyuan hy3 hy4',
  stepfun: 'stepfun step',
  nvidia: 'nvidia nemotron',
  sakana: 'sakana fugu',
  upstage: 'upstage solar',
  arcee: 'arcee trinity'
}

/** Model-name / provider alias -> canonical vendor family. */
export const VENDOR_ALIASES: ReadonlyMap<string, string> = new Map(Object.entries(FAMILIES).flatMap(([family, aliases]) => aliases.split(' ').map((a): [string, string] => [a, family])))

/** Providers that front many vendors: only the model id identifies the family. */
export const ROUTER_PROVIDERS: ReadonlySet<string> = new Set([
  'nous', 'nous-portal', 'openrouter', 'vertex', 'vertex-ai', 'vertexai', 'google-vertex', 'bedrock', 'aws-bedrock',
  'azure-foundry', 'together', 'fireworks', 'groq', 'deepinfra', 'huggingface', 'nebius', 'nvidia', 'kilocode', 'gmi',
  'novita', 'opencode-go', 'opencode-zen', 'chutes', 'cerebras', 'sambanova', 'siliconflow', 'portkey', 'ollama',
  'lmstudio', 'litellm', 'requesty', 'copilot', 'github-copilot', 'ai-gateway', 'vercel', 'custom'
])

// Aliases a token may start with (length >= 4), longest first like the backend.
const PREFIXES: readonly string[] = [...VENDOR_ALIASES.keys()].filter(a => a.length >= 4).sort((a, b) => b.length - a.length)

const str = (v: unknown) => (typeof v === 'string' ? v : '')

function vendorFromToken(raw: string): string | null {
  const token = raw.toLowerCase()
  const stem = String(token.split(/[-_]/)[0])
  const prefix = PREFIXES.find(a => token.startsWith(a))
  return VENDOR_ALIASES.get(token) ?? VENDOR_ALIASES.get(stem) ?? (prefix === undefined ? null : VENDOR_ALIASES.get(prefix) ?? null)
}

/** The vendor family of `(provider, model)`: the model id first, then a first-party provider; null when unknown. */
export function inferModelVendor(provider: unknown, model: unknown): string | null {
  for (const token of str(model).split(/[/.:@\s]+/)) {
    const vendor = vendorFromToken(token)
    if (vendor) return barrierStr(vendor)
  }
  // A blank or `auto` provider names no alias, so only routers need refusing.
  const prov = str(provider).trim().toLowerCase()
  return ROUTER_PROVIDERS.has(prov) ? null : barrierStr(vendorFromToken(prov))
}

const PLACEHOLDERS = new Set(['unknown', 'none'])

/** A non-blank stamp, trimmed and barrier-checked: `null` when tainted (fail closed), `undefined` when absent. */
function stamp(raw: unknown): string | null | undefined {
  if (typeof raw !== 'string' || !raw.trim()) return undefined
  return barrierStr(raw.trim())
}

/** `panel_vendor` -> `vendor` -> inference from `(provider, model)`; a tainted stamp fails closed to null. */
export function resolveCardVendor(card: unknown): string | null {
  for (const key of ['panel_vendor', 'vendor']) {
    const v = stamp(fieldOf(card, key))
    if (v === null) return null
    if (v !== undefined && !PLACEHOLDERS.has(v.toLowerCase())) return v
  }
  return inferModelVendor(fieldOf(card, 'provider'), fieldOf(card, 'model'))
}

// --- AI Verification model display ---------------------------------------------
// Short model names with their leading `provider/` prefixes stripped, the full `provider/model` for tooltips.
// Every displayed string passes the Information Barrier both before and after stripping (fail closed).

/** A model's short name and full `provider/model` label, both trimmed and barrier-clean. */
export interface ModelDisplay {
  readonly short: string
  readonly full: string
}

/** One lane's displayed label (never blank) and its full model tooltip, when known. */
export interface LaneModelDisplay {
  readonly label: string
  readonly full: string | null
}

/** The popover chip of a Verify Card or panel lane card. */
export interface VerifyCardBadge {
  readonly label: string
  readonly title: string
  readonly kind: 'panel' | 'verify'
  readonly vendor: string | null
  readonly model: string | null
}

const PROFILE_DEFAULT = '(profile default)'

const isAbsentModel = (raw: unknown): boolean => typeof raw !== 'string' || !raw.trim() || raw.trim().toLowerCase() === PROFILE_DEFAULT

// A present provider that fails the barrier: its model must not render at all.
const taintedProvider = (raw: unknown): boolean => typeof raw === 'string' && !!raw.trim() && !barrierStr(raw.trim())

/** The model id with every leading `provider/` prefix stripped; null when absent, malformed or tainted. */
export function shortModelName(raw: unknown): string | null {
  if (isAbsentModel(raw)) return null
  const clean = barrierStr(String(raw).trim())
  if (!clean) return null
  const leaf = clean.slice(clean.lastIndexOf('/') + 1).trim()
  return leaf.toLowerCase() === PROFILE_DEFAULT ? null : barrierStr(leaf)
}

/** A Card's `(provider, model)` as `{ short, full }`; null when the model is absent or either field is tainted. */
export function resolveCardModel(card: unknown): ModelDisplay | null {
  const provider = fieldOf(card, 'provider')
  const model = fieldOf(card, 'model')
  const short = shortModelName(model)
  if (!short) return null
  const cleanModel = barrierStr(String(model).trim())
  if (!cleanModel) return null
  if (typeof provider !== 'string' || !provider.trim()) return { short, full: cleanModel }
  const cleanProv = barrierStr(provider.trim())
  if (!cleanProv) return null
  const full = barrierStr(cleanModel.startsWith(`${cleanProv}/`) ? cleanModel : `${cleanProv}/${cleanModel}`)
  return full ? { short, full } : null
}

/** A panel lane's stored model: the full barrier-clean label, `(profile default)` when absent, else `unknown`. */
export function panelLaneModel(card: unknown): string {
  if (!isAbsentModel(fieldOf(card, 'model'))) return resolveCardModel(card)?.full ?? 'unknown'
  return taintedProvider(fieldOf(card, 'provider')) ? 'unknown' : PROFILE_DEFAULT
}

/** A lane's short model name; a legacy lane without a model shows its clean vendor; tainted fields read `unknown`. */
export function resolveLaneModel(lane: unknown): LaneModelDisplay {
  const model = fieldOf(lane, 'model')
  const provider = fieldOf(lane, 'provider')
  if (isAbsentModel(model)) {
    const vendor = fieldOf(lane, 'vendor')
    const v = !taintedProvider(provider) && typeof vendor === 'string' ? barrierStr(vendor.trim()) : null
    return { label: v ?? 'unknown', full: null }
  }
  const m = String(model).trim().toLowerCase() === 'unknown' ? null : resolveCardModel({ provider, model })
  return m ? { label: m.short, full: m.full } : { label: 'unknown', full: null }
}

function panelCardBadge(card: unknown, panelVendor: string | undefined): VerifyCardBadge | null {
  if (isAbsentModel(fieldOf(card, 'model'))) {
    if (taintedProvider(fieldOf(card, 'provider')) || !panelVendor) return null
    return { label: panelVendor, title: 'Panel lane', kind: 'panel', vendor: panelVendor, model: null }
  }
  const m = resolveCardModel(card)
  return m ? { label: m.short, title: m.full, kind: 'panel', vendor: panelVendor ?? null, model: m.short } : null
}

/** The popover model chip: a panel lane's (or a Verify Card's) short model; null leaves other Cards unchanged. */
export function verifyCardModelBadge(card: unknown, isVerifyPhase: boolean): VerifyCardBadge | null {
  const panelVendor = stamp(fieldOf(card, 'panel_vendor'))
  const panelId = stamp(fieldOf(card, 'panel_id'))
  if (panelVendor === null || panelId === null) return null
  if (panelVendor !== undefined || panelId !== undefined) return panelCardBadge(card, panelVendor)
  const m = isVerifyPhase ? resolveCardModel(card) : null
  return m ? { label: m.short, title: m.full, kind: 'verify', vendor: null, model: m.short } : null
}
