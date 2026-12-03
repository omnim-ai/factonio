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

/** The popover vendor chip: a panel lane's stamp, else a Verify Card's resolved vendor; null leaves other Cards unchanged. */
export function verifyCardVendorBadge(card: unknown, isVerifyPhase: boolean): { vendor: string; kind: 'panel' | 'verify' } | null {
  const panel = stamp(fieldOf(card, 'panel_vendor'))
  if (panel) return { vendor: panel, kind: 'panel' }
  const vendor = isVerifyPhase ? resolveCardVendor(card) : null
  return vendor ? { vendor, kind: 'verify' } : null
}
