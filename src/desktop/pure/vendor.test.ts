import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import { ROUTER_PROVIDERS, VENDOR_ALIASES, inferModelVendor, panelLaneModel, resolveCardModel, resolveCardVendor, resolveLaneModel, shortModelName, verifyCardModelBadge } from './vendor'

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

describe('shortModelName', () => {
  test('strips every leading provider/vendor prefix', () => {
    expect(['vertex/google/gemini-4-neon', 'google/gemini-4-neon', 'openai-codex/gpt-6.1-sol', 'anthropic/claude-opus-5', ' gpt-6.1-sol ', 'a / b '].map(shortModelName))
      .toEqual(['gemini-4-neon', 'gemini-4-neon', 'gpt-6.1-sol', 'claude-opus-5', 'gpt-6.1-sol', 'b'])
  })
  test('absent, placeholder, malformed or tainted models fail closed to null', () => {
    for (const raw of [undefined, null, 7, '', '   ', '(profile default)', ' (Profile Default) ', 'anthropic/', 'x/ ', 'a/(profile default)', 'holdout/claude', 'claude-holdout', 'hold_out/x/claude']) expect(shortModelName(raw)).toBeNull()
  })
  test('property: a result is trimmed, slash-free, non-blank and barrier-clean', () => {
    const seg = fc.oneof(fc.string(), fc.constantFrom('holdout', 'anthropic', ' gpt-6 ', '(profile default)', ''))
    fc.assert(fc.property(fc.array(seg, { minLength: 1, maxLength: 4 }), parts => {
      const raw = parts.join('/')
      const s = shortModelName(raw)
      if (s === null) return
      expect(s.trim()).toBe(s)
      expect(s.length > 0 && !s.includes('/')).toBe(true)
      expect(s.toLowerCase().includes('holdout')).toBe(false)
      expect(raw.trim().endsWith(s)).toBe(true)
    }), FC)
  })
})

describe('resolveCardModel / panelLaneModel', () => {
  test('short name plus full provider/model without duplicating the prefix', () => {
    expect(resolveCardModel({ provider: 'anthropic', model: 'claude-opus-5' })).toEqual({ short: 'claude-opus-5', full: 'anthropic/claude-opus-5' })
    expect(resolveCardModel({ provider: ' google ', model: 'google/gemini-4-neon' })).toEqual({ short: 'gemini-4-neon', full: 'google/gemini-4-neon' })
    expect(resolveCardModel({ provider: 'vertex', model: 'google/gemini-4-neon' })).toEqual({ short: 'gemini-4-neon', full: 'vertex/google/gemini-4-neon' })
    expect(resolveCardModel({ provider: '  ', model: ' gpt-6.1-sol ' })).toEqual({ short: 'gpt-6.1-sol', full: 'gpt-6.1-sol' })
    expect(resolveCardModel({ provider: 3, model: 'gpt-6.1-sol' })).toEqual({ short: 'gpt-6.1-sol', full: 'gpt-6.1-sol' })
  })
  test('an absent, malformed or tainted model or provider fails closed', () => {
    expect(resolveCardModel({ provider: 'anthropic', model: '(profile default)' })).toBeNull()
    expect(resolveCardModel({ provider: 'anthropic', model: 'anthropic/' })).toBeNull()
    expect(resolveCardModel({ provider: 'holdout', model: 'claude' })).toBeNull()
    expect(resolveCardModel({ provider: 'openai', model: 'holdout/gpt' })).toBeNull()
    expect(resolveCardModel(null)).toBeNull()
  })
  test('panel lanes store the full clean model, (profile default) when absent, unknown when tainted', () => {
    expect(panelLaneModel({ provider: 'openai', model: 'gpt-6.1-sol' })).toBe('openai/gpt-6.1-sol')
    expect(panelLaneModel({ provider: 'openai' })).toBe('(profile default)')
    expect(panelLaneModel({ provider: ' ', model: ' ' })).toBe('(profile default)')
    expect(panelLaneModel({ provider: 'holdout' })).toBe('unknown')
    expect(panelLaneModel({ provider: 'holdout', model: 'gpt' })).toBe('unknown')
    expect(panelLaneModel({ model: 'x/holdout' })).toBe('unknown')
  })
})

describe('resolveLaneModel', () => {
  test('a lane shows its short model with the full model on hover', () => {
    expect(resolveLaneModel({ vendor: 'google', model: 'vertex/google/gemini-4-neon' })).toEqual({ label: 'gemini-4-neon', full: 'vertex/google/gemini-4-neon' })
    expect(resolveLaneModel({ vendor: 'openai', provider: 'openai-codex', model: 'gpt-6.1-sol' })).toEqual({ label: 'gpt-6.1-sol', full: 'openai-codex/gpt-6.1-sol' })
  })
  test('a legacy model-less lane falls back to its clean vendor, else unknown', () => {
    expect(resolveLaneModel({ vendor: ' openai ', model: '(profile default)' })).toEqual({ label: 'openai', full: null })
    expect(resolveLaneModel({ vendor: 'openai' })).toEqual({ label: 'openai', full: null })
    for (const vendor of ['', '  ', 7, 'holdout/x', undefined]) expect(resolveLaneModel({ vendor })).toEqual({ label: 'unknown', full: null })
    expect(resolveLaneModel({ vendor: 'openai', provider: 'holdout' })).toEqual({ label: 'unknown', full: null })
  })
  test('an unknown or tainted model reads unknown, never its vendor', () => {
    expect(resolveLaneModel({ vendor: 'openai', model: 'Unknown' })).toEqual({ label: 'unknown', full: null })
    expect(resolveLaneModel({ vendor: 'openai', model: 'holdout/gpt' })).toEqual({ label: 'unknown', full: null })
    expect(resolveLaneModel({ vendor: 'openai', provider: 'holdout', model: 'gpt' })).toEqual({ label: 'unknown', full: null })
    expect(resolveLaneModel({ vendor: 'openai', model: 'openai/' })).toEqual({ label: 'unknown', full: null })
  })
  test('property: the label is never blank or tainted, the tooltip never tainted', () => {
    const word = fc.oneof(fc.string(), fc.constantFrom('holdout', 'a/holdout', '(profile default)', 'unknown', 'anthropic/claude-opus-5', ' openai '))
    fc.assert(fc.property(fc.record({ vendor: fc.option(word), provider: fc.option(word), model: fc.option(word) }), lane => {
      const { label, full } = resolveLaneModel(lane)
      expect(label.trim().length > 0 && label.trim() === label).toBe(true)
      expect(label.toLowerCase().includes('holdout')).toBe(false)
      expect(full === null || !full.toLowerCase().includes('holdout')).toBe(true)
    }), FC)
  })
})

describe('verifyCardModelBadge', () => {
  test('a panel lane chip shows its short model on any phase; a legacy lane its vendor', () => {
    expect(verifyCardModelBadge({ panel_vendor: ' openai ', provider: 'openai', model: 'gpt-6.1-sol' }, false)).toEqual({ label: 'gpt-6.1-sol', title: 'openai/gpt-6.1-sol', kind: 'panel', vendor: 'openai', model: 'gpt-6.1-sol' })
    expect(verifyCardModelBadge({ panel_id: 'p1', model: 'google/gemini-4-neon' }, true)).toEqual({ label: 'gemini-4-neon', title: 'google/gemini-4-neon', kind: 'panel', vendor: null, model: 'gemini-4-neon' })
    expect(verifyCardModelBadge({ panel_vendor: 'unknown' }, true)).toEqual({ label: 'unknown', title: 'Panel lane', kind: 'panel', vendor: 'unknown', model: null })
    expect(verifyCardModelBadge({ panel_id: 'p1' }, true)).toBeNull()
  })
  test('a standard Verify Card shows its short model; other Cards stay unchanged', () => {
    expect(verifyCardModelBadge({ provider: 'anthropic', model: 'claude-opus-5' }, true)).toEqual({ label: 'claude-opus-5', title: 'anthropic/claude-opus-5', kind: 'verify', vendor: null, model: 'claude-opus-5' })
    expect(verifyCardModelBadge({ provider: 'openai', model: 'gpt-6' }, false)).toBeNull()
    expect(verifyCardModelBadge({ vendor: 'google' }, true)).toBeNull()
    expect(verifyCardModelBadge({ panel_vendor: '  ', model: 'claude' }, true)).toEqual({ label: 'claude', title: 'claude', kind: 'verify', vendor: null, model: 'claude' })
  })
  test('a tainted stamp, model or provider yields no chip at all', () => {
    expect(verifyCardModelBadge({ panel_vendor: 'holdout', model: 'claude' }, true)).toBeNull()
    expect(verifyCardModelBadge({ panel_id: 'holdout/p', model: 'claude' }, true)).toBeNull()
    expect(verifyCardModelBadge({ panel_vendor: 'openai', model: 'holdout/gpt' }, true)).toBeNull()
    expect(verifyCardModelBadge({ panel_vendor: 'openai', provider: 'holdout', model: 'gpt' }, true)).toBeNull()
    expect(verifyCardModelBadge({ panel_vendor: 'openai', provider: 'holdout' }, true)).toBeNull()
    expect(verifyCardModelBadge({ provider: 'holdout', model: 'gpt' }, true)).toBeNull()
  })
})
