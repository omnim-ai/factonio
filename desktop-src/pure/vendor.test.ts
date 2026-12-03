import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import { ROUTER_PROVIDERS, VENDOR_ALIASES, inferModelVendor, resolveCardVendor, verifyCardVendorBadge } from './vendor'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1409, numRuns: 100 } as const

// `vocabulary.py` VENDOR_ALIASES, verbatim: the client mirror must match it alias for alias.
const PY_ALIASES: Record<string, string> = {
  anthropic: 'anthropic', claude: 'anthropic', openai: 'openai', gpt: 'openai', chatgpt: 'openai', codex: 'openai', o1: 'openai', o3: 'openai', o4: 'openai',
  azure: 'openai', google: 'google', gemini: 'google', gemma: 'google', palm: 'google', meta: 'meta', llama: 'meta', mistral: 'mistral', mistralai: 'mistral',
  mixtral: 'mistral', codestral: 'mistral', devstral: 'mistral', magistral: 'mistral', ministral: 'mistral', pixtral: 'mistral', xai: 'xai', 'x-ai': 'xai',
  grok: 'xai', deepseek: 'deepseek', qwen: 'qwen', qwq: 'qwen', alibaba: 'qwen', dashscope: 'qwen', moonshot: 'moonshot', moonshotai: 'moonshot', kimi: 'moonshot',
  zai: 'zhipu', 'z-ai': 'zhipu', zhipu: 'zhipu', glm: 'zhipu', cohere: 'cohere', command: 'cohere', amazon: 'amazon', nova: 'amazon', nous: 'nous',
  nousresearch: 'nous', hermes: 'nous', minimax: 'minimax', microsoft: 'microsoft', phi: 'microsoft', xiaomi: 'xiaomi', mimo: 'xiaomi', tencent: 'tencent',
  hunyuan: 'tencent', hy3: 'tencent', hy4: 'tencent', stepfun: 'stepfun', step: 'stepfun', nvidia: 'nvidia', nemotron: 'nvidia', sakana: 'sakana', fugu: 'sakana',
  upstage: 'upstage', solar: 'upstage', arcee: 'arcee', trinity: 'arcee'
}

const PY_ROUTERS = [
  'nous', 'nous-portal', 'openrouter', 'vertex', 'vertex-ai', 'vertexai', 'google-vertex', 'bedrock', 'aws-bedrock', 'azure-foundry', 'together', 'fireworks',
  'groq', 'deepinfra', 'huggingface', 'nebius', 'nvidia', 'kilocode', 'gmi', 'novita', 'opencode-go', 'opencode-zen', 'chutes', 'cerebras', 'sambanova',
  'siliconflow', 'portkey', 'ollama', 'lmstudio', 'litellm', 'requesty', 'copilot', 'github-copilot', 'ai-gateway', 'vercel', 'custom'
]

describe('vendor tables mirror vocabulary.py', () => {
  test('every alias and router, nothing more', () => {
    expect(Object.fromEntries(VENDOR_ALIASES)).toEqual(PY_ALIASES)
    expect([...ROUTER_PROVIDERS].sort()).toEqual([...PY_ROUTERS].sort())
  })
  test('every alias resolves as a model id and as a first-party provider (unless a router)', () => {
    for (const [alias, family] of Object.entries(PY_ALIASES)) {
      expect(inferModelVendor(null, alias)).toBe(family)
      expect(inferModelVendor(null, alias.toUpperCase())).toBe(family)
      expect(inferModelVendor(` ${alias.toUpperCase()} `, null)).toBe(PY_ROUTERS.includes(alias) ? null : family)
    }
  })
  test('every router defers to the model id and never names a vendor itself', () => {
    for (const router of PY_ROUTERS) {
      expect(inferModelVendor(router, 'mystery-1')).toBeNull()
      expect(inferModelVendor(router.toUpperCase(), 'anthropic/claude-opus-5')).toBe('anthropic')
    }
  })
})

describe('inferModelVendor', () => {
  test('router model ids resolve to the underlying family', () => {
    expect(inferModelVendor('vertex', 'gemini-2.5-pro')).toBe('google')
    expect(inferModelVendor('openrouter', 'openai/gpt-5')).toBe('openai')
    expect(inferModelVendor('nous', 'anthropic/claude-opus-4')).toBe('anthropic')
    expect(inferModelVendor('bedrock', 'us.anthropic.claude-sonnet-4-5')).toBe('anthropic')
  })
  test('exact alias, then stem before - or _, then a >= 4 character prefix', () => {
    expect(inferModelVendor(null, 'gpt-6.1-sol')).toBe('openai')
    expect(inferModelVendor(null, 'glm_4')).toBe('zhipu')
    expect(inferModelVendor(null, 'glm-4')).toBe('zhipu')
    expect(inferModelVendor(null, 'x-ai')).toBe('xai')
    expect(inferModelVendor(null, 'claudeopus')).toBe('anthropic')
    expect(inferModelVendor(null, 'mistralaix')).toBe('mistral')
    expect(inferModelVendor(null, 'moonshotai2')).toBe('moonshot')
    expect(inferModelVendor(null, 'stepfunx')).toBe('stepfun')
    expect(inferModelVendor(null, 'gptx')).toBeNull()
    expect(inferModelVendor(null, 'o1x')).toBeNull()
  })
  test('every token separator splits the model id', () => {
    for (const sep of ['/', '.', ':', '@', ' ', '\t', '//']) expect(inferModelVendor(null, `acme${sep}glm`)).toBe('zhipu')
    expect(inferModelVendor(null, 'acme-glm')).toBeNull()
  })
  test('the provider only answers when the model is unknown; blank, auto, routers and non-strings fail closed', () => {
    expect(inferModelVendor('anthropic', 'gpt-5')).toBe('openai')
    expect(inferModelVendor('Anthropic', 'mystery')).toBe('anthropic')
    expect(inferModelVendor('auto', 'mystery')).toBeNull()
    expect(inferModelVendor(' AUTO ', null)).toBeNull()
    expect(inferModelVendor('', '')).toBeNull()
    expect(inferModelVendor('   ', '  ')).toBeNull()
    expect(inferModelVendor(7, 9)).toBeNull()
    expect(inferModelVendor(['anthropic'], { model: 'claude' })).toBeNull()
    expect(inferModelVendor('acme', 'mystery')).toBeNull()
    expect(inferModelVendor(null, 'constructor')).toBeNull()
    expect(inferModelVendor('__proto__', 'toString')).toBeNull()
  })
  test('property: the result is null or a known family', () => {
    const families = new Set(Object.values(PY_ALIASES))
    fc.assert(fc.property(fc.option(fc.string()), fc.option(fc.string()), (p, m) => {
      const v = inferModelVendor(p, m)
      expect(v === null || families.has(v)).toBe(true)
    }), FC)
  })
})

describe('resolveCardVendor', () => {
  test('panel_vendor, then vendor, then inference from (provider, model)', () => {
    expect(resolveCardVendor({ panel_vendor: ' Anthropic ', vendor: 'openai', model: 'gemini' })).toBe('Anthropic')
    expect(resolveCardVendor({ vendor: ' openai ', model: 'gemini' })).toBe('openai')
    expect(resolveCardVendor({ provider: 'vertex', model: 'gemini-2.5-pro' })).toBe('google')
    expect(resolveCardVendor({ panel_vendor: 'unknown', vendor: 'NONE', provider: 'anthropic', model: 'mystery' })).toBe('anthropic')
    expect(resolveCardVendor({ panel_vendor: ' ', vendor: '', model: 'claude' })).toBe('anthropic')
    expect(resolveCardVendor({ panel_vendor: 5, vendor: null, model: 'claude' })).toBe('anthropic')
    expect(resolveCardVendor({ provider: 'openrouter', model: 'mystery' })).toBeNull()
    expect(resolveCardVendor(null)).toBeNull()
    expect(resolveCardVendor('claude')).toBeNull()
  })
  test('a tainted stamp fails closed without falling back', () => {
    expect(resolveCardVendor({ panel_vendor: 'holdout', vendor: 'openai', model: 'claude' })).toBeNull()
    expect(resolveCardVendor({ vendor: 'see holdout/x', model: 'claude' })).toBeNull()
  })
  test('property: never a tainted, blank or placeholder string', () => {
    const word = fc.oneof(fc.string(), fc.constantFrom('holdout', 'HOLDOUT/a', 'unknown', 'None', 'anthropic', ' openai '))
    fc.assert(fc.property(fc.record({ panel_vendor: fc.option(word), vendor: fc.option(word), provider: fc.option(word), model: fc.option(word) }), card => {
      const v = resolveCardVendor(card)
      if (v === null) return
      expect(v.toLowerCase().includes('holdout')).toBe(false)
      expect(v.trim()).toBe(v)
      expect(v.length > 0 && !['unknown', 'none'].includes(v.toLowerCase())).toBe(true)
    }), FC)
  })
})

describe('verifyCardVendorBadge', () => {
  test('a panel lane keeps its panel chip on any phase', () => {
    expect(verifyCardVendorBadge({ panel_vendor: ' openai ', model: 'claude' }, false)).toEqual({ vendor: 'openai', kind: 'panel' })
    expect(verifyCardVendorBadge({ panel_vendor: 'unknown' }, true)).toEqual({ vendor: 'unknown', kind: 'panel' })
  })
  test('a standard Verify Card shows its resolved vendor; other Cards stay unchanged', () => {
    expect(verifyCardVendorBadge({ provider: 'openai', model: 'gpt-6' }, true)).toEqual({ vendor: 'openai', kind: 'verify' })
    expect(verifyCardVendorBadge({ vendor: 'google' }, true)).toEqual({ vendor: 'google', kind: 'verify' })
    expect(verifyCardVendorBadge({ provider: 'openai', model: 'gpt-6' }, false)).toBeNull()
    expect(verifyCardVendorBadge({ provider: 'openrouter', model: 'mystery' }, true)).toBeNull()
  })
  test('a tainted panel stamp yields no chip at all', () => {
    expect(verifyCardVendorBadge({ panel_vendor: 'holdout', model: 'claude' }, true)).toBeNull()
    expect(verifyCardVendorBadge({ panel_vendor: '  ', model: 'claude' }, true)).toEqual({ vendor: 'anthropic', kind: 'verify' })
  })
})
