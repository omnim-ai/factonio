import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { InlineToken, MarkdownBlock } from '../types/domain'
import { parseInlineMarkdown, parseMarkdownBlocks, reportView, safeMarkdownHref } from './markdown'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1106, numRuns: 100 } as const

const BLOCK_TYPES = new Set(['heading', 'paragraph', 'code', 'quote', 'list', 'table', 'rule'])
const INLINE_TYPES = new Set(['text', 'code', 'strong', 'em', 'link'])

describe('safeMarkdownHref', () => {
  test('absolute https URLs normalise through URL.href', () => {
    expect(safeMarkdownHref('https://example.com')).toBe('https://example.com/')
    expect(safeMarkdownHref('  https://a.b/x?q=1#h  ')).toBe('https://a.b/x?q=1#h')
    expect(safeMarkdownHref('HTTPS://A.B/Path')).toBe('https://a.b/Path')
    expect(safeMarkdownHref('\thttps://a.b\n')).toBe('https://a.b/')
  })
  test('the whole string must be unquoted, space-free https', () => {
    expect(safeMarkdownHref('https://a.b/ c')).toBeNull()
    for (const bad of ['https://a.b/"x', "https://a.b/'x", 'https://a.b/<x', 'https://a.b/>x', 'https://a.b/\\x', 'https://a.b/`x']) expect(safeMarkdownHref(bad)).toBeNull()
    expect(safeMarkdownHref('xhttps://a.b')).toBeNull()
    expect(safeMarkdownHref('https://')).toBeNull()
    expect(safeMarkdownHref('https:/a.b')).toBeNull()
    expect(safeMarkdownHref('https://%68oldout.example/a')).toBeNull()
  })
  test('non-https schemes, relative and file paths are rejected', () => {
    for (const bad of ['http://a.b', 'javascript:alert(1)', 'data:text/html,<b>x</b>', '/relative', 'a.b/c', 'file:///etc/passwd', 'ftp://a.b', '//a.b', 'mailto:x@y.z']) expect(safeMarkdownHref(bad)).toBeNull()
  })
  test('credentials, unparsable hosts and holdout mentions are rejected', () => {
    expect(safeMarkdownHref('https://user@a.b')).toBeNull()
    expect(safeMarkdownHref('https://user:pw@a.b')).toBeNull()
    expect(safeMarkdownHref('https://:pw@a.b')).toBeNull()
    expect(safeMarkdownHref('https://[')).toBeNull()
    expect(safeMarkdownHref('https://a.b/HoldOut/x')).toBeNull()
    expect(safeMarkdownHref('https://holdout.example')).toBeNull()
  })
  test('wrong types read as text', () => {
    for (const v of [null, undefined, 0, 1, Number.NaN, true, {}, []]) expect(safeMarkdownHref(v)).toBeNull()
    expect(safeMarkdownHref({ toString: () => 'https://a.b' })).toBe('https://a.b/')
  })
  test('property: no non-https href ever survives', () => {
    const scheme = fc.constantFrom('http://', 'javascript:', 'data:', 'file://', 'vbscript:', '', '//', 'ftp://', ' javascript:')
    fc.assert(fc.property(scheme, fc.string({ maxLength: 12 }), (s, rest) => {
      expect(safeMarkdownHref(s + rest)).toBeNull()
    }), FC)
  })
  test('property: any result is an https href without holdout', () => {
    fc.assert(fc.property(fc.oneof(fc.webUrl(), fc.string({ maxLength: 16 }).map(s => `https://${s}`)), u => {
      const h = safeMarkdownHref(u)
      if (h !== null) {
        expect(h.startsWith('https://')).toBe(true)
        expect(/holdout/i.test(h)).toBe(false)
      }
    }), FC)
  })
})

describe('parseInlineMarkdown', () => {
  test('empty and nullish input yields no tokens', () => {
    expect(parseInlineMarkdown('')).toEqual([])
    expect(parseInlineMarkdown(null)).toEqual([])
    expect(parseInlineMarkdown(undefined)).toEqual([])
    expect(parseInlineMarkdown(42)).toEqual([{ type: 'text', text: '42' }])
  })
  test('mixed tokens with surrounding text', () => {
    expect(parseInlineMarkdown('a `b` **c** *d* [e](https://f.g/h) i')).toEqual([
      { type: 'text', text: 'a ' },
      { type: 'code', text: 'b' },
      { type: 'text', text: ' ' },
      { type: 'strong', text: 'c' },
      { type: 'text', text: ' ' },
      { type: 'em', text: 'd' },
      { type: 'text', text: ' ' },
      { type: 'link', text: 'e', href: 'https://f.g/h' },
      { type: 'text', text: ' i' }
    ])
  })
  test('adjacent tokens produce no empty text tokens', () => {
    expect(parseInlineMarkdown('`a``b`')).toEqual([{ type: 'code', text: 'a' }, { type: 'code', text: 'b' }])
    expect(parseInlineMarkdown('**x***y*')).toEqual([{ type: 'strong', text: 'x' }, { type: 'em', text: 'y' }])
    expect(parseInlineMarkdown('[a](https://b.c)')).toEqual([{ type: 'link', text: 'a', href: 'https://b.c/' }])
    expect(parseInlineMarkdown('`ab`**cd**[ef](https://x.y)')).toEqual([{ type: 'code', text: 'ab' }, { type: 'strong', text: 'cd' }, { type: 'link', text: 'ef', href: 'https://x.y/' }])
  })
  test('unsafe links stay literal text', () => {
    expect(parseInlineMarkdown('[x](javascript:alert(1))')).toEqual([{ type: 'text', text: '[x](javascript:alert(1)' }, { type: 'text', text: ')' }])
    expect(parseInlineMarkdown('see [x](http://a.b)!')).toEqual([{ type: 'text', text: 'see ' }, { type: 'text', text: '[x](http://a.b)' }, { type: 'text', text: '!' }])
    expect(parseInlineMarkdown('[x](https://a.b/holdout)')).toEqual([{ type: 'text', text: '[x](https://a.b/holdout)' }])
    expect(parseInlineMarkdown('[x](https://u@a.b)')).toEqual([{ type: 'text', text: '[x](https://u@a.b)' }])
  })
  test('non-matching markers stay text', () => {
    expect(parseInlineMarkdown('* a*')).toEqual([{ type: 'text', text: '* a*' }])
    expect(parseInlineMarkdown('`a\nb`')).toEqual([{ type: 'text', text: '`a\nb`' }])
    expect(parseInlineMarkdown('``')).toEqual([{ type: 'text', text: '``' }])
    expect(parseInlineMarkdown('****')).toEqual([{ type: 'text', text: '****' }])
    expect(parseInlineMarkdown('[](https://a.b)')).toEqual([{ type: 'text', text: '[](https://a.b)' }])
    expect(parseInlineMarkdown('*a b*')).toEqual([{ type: 'em', text: 'a b' }])
  })
  test('HTML stays text', () => {
    expect(parseInlineMarkdown('<script>alert(1)</script>')).toEqual([{ type: 'text', text: '<script>alert(1)</script>' }])
    expect(parseInlineMarkdown('<b>**x**</b>')).toEqual([{ type: 'text', text: '<b>' }, { type: 'strong', text: 'x' }, { type: 'text', text: '</b>' }])
  })
  test('property: marker-free text is a single verbatim text token', () => {
    const arb = fc.string({ minLength: 1, maxLength: 20 }).filter(s => !/[`*[]/.test(s))
    fc.assert(fc.property(arb, s => {
      expect(parseInlineMarkdown(s)).toEqual([{ type: 'text', text: s }])
    }), FC)
  })
  test('property: tokens are typed, non-empty text, and links are https only', () => {
    const piece = fc.constantFrom('a', ' ', '`', '*', '**', '[', ']', '(', ')', 'https://x.y', 'http://x.y', 'javascript:', '<b>', '\n', 'holdout')
    fc.assert(fc.property(fc.array(piece, { maxLength: 14 }), parts => {
      const toks: InlineToken[] = parseInlineMarkdown(parts.join(''))
      for (const t of toks) {
        expect(INLINE_TYPES.has(t.type)).toBe(true)
        expect(t.text.length > 0).toBe(true)
        if (t.type === 'link') expect(t.href.startsWith('https://')).toBe(true)
      }
    }), FC)
  })
})

describe('parseMarkdownBlocks', () => {
  test('empty / blank / nullish input yields no blocks', () => {
    expect(parseMarkdownBlocks('')).toEqual([])
    expect(parseMarkdownBlocks('  \n\t\n')).toEqual([])
    expect(parseMarkdownBlocks(null)).toEqual([])
    expect(parseMarkdownBlocks(undefined)).toEqual([])
    expect(parseMarkdownBlocks(7)).toEqual([{ type: 'paragraph', text: '7' }])
  })
  test('headings clamp to level 4 and strip closing hashes', () => {
    expect(parseMarkdownBlocks('# Title')).toEqual([{ type: 'heading', level: 1, text: 'Title' }])
    expect(parseMarkdownBlocks('## Two ##  ')).toEqual([{ type: 'heading', level: 2, text: 'Two' }])
    expect(parseMarkdownBlocks('#### Four')).toEqual([{ type: 'heading', level: 4, text: 'Four' }])
    expect(parseMarkdownBlocks('##### Five')).toEqual([{ type: 'heading', level: 4, text: 'Five' }])
    expect(parseMarkdownBlocks('###### Six')).toEqual([{ type: 'heading', level: 4, text: 'Six' }])
    expect(parseMarkdownBlocks('####### Seven')).toEqual([{ type: 'paragraph', text: '####### Seven' }])
    expect(parseMarkdownBlocks('#nospace')).toEqual([{ type: 'paragraph', text: '#nospace' }])
    expect(parseMarkdownBlocks('# a\n# b')).toEqual([{ type: 'heading', level: 1, text: 'a' }, { type: 'heading', level: 1, text: 'b' }])
  })
  test('fenced code blocks', () => {
    expect(parseMarkdownBlocks('```ts\nconst a = 1\n  x\n```\nafter')).toEqual([{ type: 'code', lang: 'ts', text: 'const a = 1\n  x' }, { type: 'paragraph', text: 'after' }])
    expect(parseMarkdownBlocks('```\na\nb')).toEqual([{ type: 'code', lang: null, text: 'a\nb' }])
    expect(parseMarkdownBlocks('~~~ c++\n```\n~~~')).toEqual([{ type: 'code', lang: 'c++', text: '```' }])
    expect(parseMarkdownBlocks('  ```sh\n\n<b>x</b>\n  ```  \n')).toEqual([{ type: 'code', lang: 'sh', text: '\n<b>x</b>' }])
    expect(parseMarkdownBlocks('```\n```')).toEqual([{ type: 'code', lang: null, text: '' }])
  })
  test('quotes join consecutive lines', () => {
    expect(parseMarkdownBlocks('> a\n>b\n  >  c\nd')).toEqual([{ type: 'quote', text: 'a b  c' }, { type: 'paragraph', text: 'd' }])
    expect(parseMarkdownBlocks('>')).toEqual([{ type: 'quote', text: '' }])
    expect(parseMarkdownBlocks('> x \n\n> y')).toEqual([{ type: 'quote', text: 'x' }, { type: 'quote', text: 'y' }])
  })
  test('horizontal rules', () => {
    for (const r of ['---', '***', '___', '- - -', ' * * * ', '-----']) expect(parseMarkdownBlocks(r)).toEqual([{ type: 'rule' }])
    expect(parseMarkdownBlocks('--')).toEqual([{ type: 'paragraph', text: '--' }])
    expect(parseMarkdownBlocks('-*-')).toEqual([{ type: 'paragraph', text: '-*-' }])
    expect(parseMarkdownBlocks('---\nx')).toEqual([{ type: 'rule' }, { type: 'paragraph', text: 'x' }])
  })
  test('lists split on ordered/unordered changes', () => {
    expect(parseMarkdownBlocks('- a\n* b\n  + c')).toEqual([{ type: 'list', ordered: false, items: ['a', 'b', 'c'] }])
    expect(parseMarkdownBlocks('1. x\n22) y')).toEqual([{ type: 'list', ordered: true, items: ['x', 'y'] }])
    expect(parseMarkdownBlocks('- a\n1. b\n- c')).toEqual([
      { type: 'list', ordered: false, items: ['a'] },
      { type: 'list', ordered: true, items: ['b'] },
      { type: 'list', ordered: false, items: ['c'] }
    ])
    expect(parseMarkdownBlocks('- a\ntext')).toEqual([{ type: 'list', ordered: false, items: ['a'] }, { type: 'paragraph', text: 'text' }])
    expect(parseMarkdownBlocks('-a')).toEqual([{ type: 'paragraph', text: '-a' }])
    expect(parseMarkdownBlocks('1.x')).toEqual([{ type: 'paragraph', text: '1.x' }])
  })
  test('tables', () => {
    expect(parseMarkdownBlocks('| a | b |\n|---|:-:|\n| 1 | 2 |\n3 | 4\n\nafter')).toEqual([
      { type: 'table', head: ['a', 'b'], rows: [['1', '2'], ['3', '4']] },
      { type: 'paragraph', text: 'after' }
    ])
    expect(parseMarkdownBlocks('a|b\n-|-\nno pipe')).toEqual([{ type: 'table', head: ['a', 'b'], rows: [] }, { type: 'paragraph', text: 'no pipe' }])
    expect(parseMarkdownBlocks('|x|\n|--|')).toEqual([{ type: 'table', head: ['x'], rows: [] }])
    expect(parseMarkdownBlocks('a | b\n| x |')).toEqual([{ type: 'paragraph', text: 'a | b | x |' }])
    expect(parseMarkdownBlocks('a | b')).toEqual([{ type: 'paragraph', text: 'a | b' }])
    expect(parseMarkdownBlocks('a | b\n|=|')).toEqual([{ type: 'paragraph', text: 'a | b |=|' }])
  })
  test('paragraphs join lines until a blank line or a new block', () => {
    expect(parseMarkdownBlocks('  a\n  b  \n\nc')).toEqual([{ type: 'paragraph', text: 'a b' }, { type: 'paragraph', text: 'c' }])
    expect(parseMarkdownBlocks('a\n# h')).toEqual([{ type: 'paragraph', text: 'a' }, { type: 'heading', level: 1, text: 'h' }])
    expect(parseMarkdownBlocks('a\n> q')).toEqual([{ type: 'paragraph', text: 'a' }, { type: 'quote', text: 'q' }])
    expect(parseMarkdownBlocks('a\n```\nc\n```')).toEqual([{ type: 'paragraph', text: 'a' }, { type: 'code', lang: null, text: 'c' }])
    expect(parseMarkdownBlocks('a\n~~~\nc')).toEqual([{ type: 'paragraph', text: 'a' }, { type: 'code', lang: null, text: 'c' }])
    expect(parseMarkdownBlocks('a\n- b')).toEqual([{ type: 'paragraph', text: 'a' }, { type: 'list', ordered: false, items: ['b'] }])
    expect(parseMarkdownBlocks('a\nb|c\n-|-')).toEqual([{ type: 'paragraph', text: 'a' }, { type: 'table', head: ['b', 'c'], rows: [] }])
    expect(parseMarkdownBlocks('a\n#b\n####### c')).toEqual([{ type: 'paragraph', text: 'a #b ####### c' }])
  })
  test('block regexes are anchored at line start/end', () => {
    expect(parseMarkdownBlocks('a - b')).toEqual([{ type: 'paragraph', text: 'a - b' }])
    expect(parseMarkdownBlocks('x ```')).toEqual([{ type: 'paragraph', text: 'x ```' }])
    expect(parseMarkdownBlocks('x ---')).toEqual([{ type: 'paragraph', text: 'x ---' }])
    expect(parseMarkdownBlocks('--- x')).toEqual([{ type: 'paragraph', text: '--- x' }])
    expect(parseMarkdownBlocks('#  a')).toEqual([{ type: 'heading', level: 1, text: 'a' }])
    expect(parseMarkdownBlocks('> x\na > b')).toEqual([{ type: 'quote', text: 'x' }, { type: 'paragraph', text: 'a > b' }])
    expect(parseMarkdownBlocks('a\n## h')).toEqual([{ type: 'paragraph', text: 'a' }, { type: 'heading', level: 2, text: 'h' }])
    expect(parseMarkdownBlocks('a\n   \nb')).toEqual([{ type: 'paragraph', text: 'a' }, { type: 'paragraph', text: 'b' }])
    expect(parseMarkdownBlocks('```\na ```\n```')).toEqual([{ type: 'code', lang: null, text: 'a ```' }])
  })
  test('list ordering detection and marker stripping', () => {
    expect(parseMarkdownBlocks('-   a')).toEqual([{ type: 'list', ordered: false, items: ['a'] }])
    expect(parseMarkdownBlocks('- 1 x\n- 2 y')).toEqual([{ type: 'list', ordered: false, items: ['1 x', '2 y'] }])
    expect(parseMarkdownBlocks(' 1. a\n  2. b')).toEqual([{ type: 'list', ordered: true, items: ['a', 'b'] }])
  })
  test('table detection edge cases', () => {
    expect(parseMarkdownBlocks('abc\n---')).toEqual([{ type: 'paragraph', text: 'abc ---' }])
    expect(parseMarkdownBlocks('abc\n|---|')).toEqual([{ type: 'paragraph', text: 'abc |---|' }])
    expect(parseMarkdownBlocks('a|b\n---')).toEqual([{ type: 'paragraph', text: 'a|b ---' }])
    expect(parseMarkdownBlocks('a | b\n| x-y |')).toEqual([{ type: 'paragraph', text: 'a | b | x-y |' }])
    expect(parseMarkdownBlocks('a|b\n|-|x')).toEqual([{ type: 'paragraph', text: 'a|b |-|x' }])
    expect(parseMarkdownBlocks('a|b\nx|-|')).toEqual([{ type: 'paragraph', text: 'a|b x|-|' }])
    expect(parseMarkdownBlocks('a|b\n|-|--x')).toEqual([{ type: 'paragraph', text: 'a|b |-|--x' }])
    expect(parseMarkdownBlocks(' | a | b |  \n  | :--: |  --  |  ')).toEqual([{ type: 'table', head: ['a', 'b'], rows: [] }])
    expect(parseMarkdownBlocks('a | b |\n| -- | --- |\nc|d|')).toEqual([{ type: 'table', head: ['a', 'b'], rows: [['c', 'd']] }])
    expect(parseMarkdownBlocks('a|b\n|-|--|')).toEqual([{ type: 'table', head: ['a', 'b'], rows: [] }])
  })
  test('CRLF and CR line endings normalise', () => {
    expect(parseMarkdownBlocks('a\r\nb\rc\r\n\r\nd')).toEqual([{ type: 'paragraph', text: 'a b c' }, { type: 'paragraph', text: 'd' }])
  })
  test('HTML stays text', () => {
    expect(parseMarkdownBlocks('<script>alert(1)</script>\n<img src=x onerror=y>')).toEqual([{ type: 'paragraph', text: '<script>alert(1)</script> <img src=x onerror=y>' }])
  })
  test('property: never throws, emits only known block types, terminates', () => {
    const line = fc.constantFrom('', '# h', '```', '~~~', '> q', '- i', '1. o', '|a|b|', '|-|-|', '---', 'text', '<b>x</b>', '  ', '#######')
    fc.assert(fc.property(fc.array(line, { maxLength: 12 }), ls => {
      const blocks: MarkdownBlock[] = parseMarkdownBlocks(ls.join('\n'))
      expect(blocks.length <= ls.length).toBe(true)
      for (const b of blocks) expect(BLOCK_TYPES.has(b.type)).toBe(true)
    }), FC)
  })
})

describe('reportView', () => {
  test('missing or malformed payloads do not exist', () => {
    for (const d of [null, undefined, 'x', 1, [], [{ exists: true, content: 'x' }], {}, { exists: true }, { exists: 'true', content: 'x' }, { exists: 1, content: 'x' }, { exists: true, content: 5 }, { exists: false, content: 'x' }]) expect(reportView(d)).toEqual({ exists: false })
  })
  test('plain content with defaults', () => {
    expect(reportView({ exists: true, content: 'a\nb' })).toEqual({ exists: true, content: 'a\nb', truncated: false, redacted: false, sizeBytes: 3, shownBytes: 3, updated: null })
    expect(reportView({ exists: true, content: '' })).toEqual({ exists: true, content: '', truncated: false, redacted: false, sizeBytes: 0, shownBytes: 0, updated: null })
  })
  test('holdout lines are redacted and flagged', () => {
    expect(reportView({ exists: true, content: 'a\nsee HoldOut/x\nb', truncated: true })).toEqual({ exists: true, content: 'a\n[redacted]\nb', truncated: true, redacted: true, sizeBytes: 17, shownBytes: 14, updated: null })
  })
  test('flags pass through only when exactly true', () => {
    const v = reportView({ exists: true, content: 'x', truncated: 'true', redacted: 1 })
    expect(v).toEqual({ exists: true, content: 'x', truncated: false, redacted: false, sizeBytes: 1, shownBytes: 1, updated: null })
    expect(reportView({ exists: true, content: 'x', redacted: true })).toEqual({ exists: true, content: 'x', truncated: false, redacted: true, sizeBytes: 1, shownBytes: 1, updated: null })
  })
  test('size_bytes: finite non-negative numbers win, anything else falls back to utf8 length', () => {
    const size = (s: unknown) => {
      const v = reportView({ exists: true, content: 'é€', size_bytes: s })
      return v.exists ? v.sizeBytes : -99
    }
    expect(size(0)).toBe(0)
    expect(size(1234)).toBe(1234)
    expect(size(-1)).toBe(5)
    expect(size(-0.5)).toBe(5)
    expect(size(Number.NaN)).toBe(5)
    expect(size(Number.POSITIVE_INFINITY)).toBe(5)
    expect(size('12')).toBe(5)
    expect(size(null)).toBe(5)
  })
  test('updated_at renders as a local clock, otherwise null', () => {
    const iso = '2026-01-02T03:04:05.123456Z'
    const expected = new Date(Date.parse('2026-01-02T03:04:05.123Z')).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false })
    const upd = (u: unknown) => {
      const v = reportView({ exists: true, content: 'x', updated_at: u })
      return v.exists ? v.updated : 'missing'
    }
    expect(upd(iso)).toBe(expected)
    expect(upd('garbage')).toBe('—')
    expect(upd(1700000000000)).toBeNull()
    expect(upd(undefined)).toBeNull()
  })
  test('property: shown content never mentions holdout and redaction is consistent', () => {
    const line = fc.oneof(fc.string({ maxLength: 8 }), fc.constantFrom('holdout', 'x HOLDOUT y', 'hold out', '[redacted]'))
    fc.assert(fc.property(fc.array(line, { maxLength: 6 }), ls => {
      const content = ls.join('\n')
      const v = reportView({ exists: true, content })
      if (!v.exists) throw new Error('expected report')
      expect(/holdout/i.test(v.content)).toBe(false)
      expect(v.content.split('\n').length).toBe(content.split('\n').length)
      expect(v.redacted).toBe(v.content !== content)
    }), FC)
  })
})
