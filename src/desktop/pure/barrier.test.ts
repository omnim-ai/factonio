import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { Card } from '../types/domain'
import {
  ANSI_RE, FULL_SHA_RE, HEX_SHA, REPO_PATH, WITHHELD, arrayOr, barrierStr, cardText, domSafe, domToken, fieldOf,
  formatReplyPrompt, isHostPathValue, isPlainRecord, mentionsHoldout, needsInput, recordOr, safeBasename, safeEvidence, safeHttpsUrl,
  stripHoldout, stripHostPaths, stripTag, withCanonicalKey,
} from './barrier'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1101, numRuns: 100 } as const

const nest = (n: number, leaf: unknown): unknown => (n <= 0 ? leaf : [nest(n - 1, leaf)])
const nestObj = (n: number, leaf: unknown): unknown => (n <= 0 ? leaf : { k: nestObj(n - 1, leaf) })
const safeWord = fc.stringMatching(/^[a-gi-z ]{0,8}$/)

describe('REPO_PATH', () => {
  test('owner/repo or a nested group path', () => {
    for (const s of ['a/b', 'A_.-9/x.Y_-', 'o/r', 'g/sub/deep/r']) expect(REPO_PATH.test(s)).toBe(true)
    for (const s of ['', 'a', 'a/', '/b', 'a//b', 'a/b/', ' a/b', 'a/b ', 'a b/c', 'a/b\n', 'a\\b', 'é/b']) expect(REPO_PATH.test(s)).toBe(false)
  })
})

describe('JSON narrowing', () => {
  test('isPlainRecord', () => {
    expect(isPlainRecord({})).toBe(true)
    expect(isPlainRecord({ a: 1 })).toBe(true)
    for (const v of [[], [1], null, undefined, 0, 1, '', 'x', true, false]) expect(isPlainRecord(v)).toBe(false)
  })
  test('recordOr keeps objects (arrays included) by reference', () => {
    const o = { a: 1 }
    const a = [1]
    expect(recordOr(o)).toBe(o)
    expect(recordOr(a) as unknown).toBe(a)
    for (const v of [null, undefined, 0, 1, '', 'x', true, false]) expect(recordOr(v)).toStrictEqual({})
  })
  test('fieldOf', () => {
    expect(fieldOf(null, 'a')).toBeUndefined()
    expect(fieldOf(undefined, 'a')).toBeUndefined()
    expect(fieldOf({ a: 1 }, 'a')).toBe(1)
    expect(fieldOf({ a: 1 }, 'b')).toBeUndefined()
    expect(fieldOf('abc', 'length')).toBe(3)
    expect(fieldOf(0, 'x')).toBeUndefined()
  })
  test('withCanonicalKey selects by own presence and always drops the legacy key', () => {
    const r = { a: 1, old: 'p' }
    expect(withCanonicalKey({ a: 1, k: 'f', old: 'p' }, 'k', 'old')).toStrictEqual({ a: 1, k: 'f' })
    expect(withCanonicalKey({ k: null, old: 'p' }, 'k', 'old')).toStrictEqual({ k: null })
    expect(withCanonicalKey(r, 'k', 'old')).toStrictEqual({ a: 1, k: 'p' })
    expect(r).toStrictEqual({ a: 1, old: 'p' })
    expect(withCanonicalKey({ a: 1 }, 'k', 'old')).toStrictEqual({ a: 1 })
  })
  test('arrayOr', () => {
    const a = [1, 2]
    expect(arrayOr(a)).toBe(a)
    for (const v of [null, undefined, {}, 'ab', 3, { length: 1 }]) expect(arrayOr(v)).toStrictEqual([])
  })
})

describe('ANSI_RE', () => {
  test('strips every CSI escape sequence', () => {
    expect('a\x1b[31mb\x1b[0mc'.replace(ANSI_RE, '')).toBe('abc')
    expect('x\x1b[1;2?my'.replace(ANSI_RE, '')).toBe('xy')
    expect('x\x1b[ qy'.replace(ANSI_RE, '')).toBe('xy')
    expect('x\x1b[!/@y'.replace(ANSI_RE, '')).toBe('xy')
    expect('x\x1b[~y'.replace(ANSI_RE, '')).toBe('xy')
    expect('x\x1b[12;34Hy'.replace(ANSI_RE, '')).toBe('xy')
    // Not CSI: kept verbatim.
    expect('x[31my'.replace(ANSI_RE, '')).toBe('x[31my')
    expect('x\x1b]31my'.replace(ANSI_RE, '')).toBe('x\x1b]31my')
    expect('x\x1b[31\x7fy'.replace(ANSI_RE, '')).toBe('x\x1b[31\x7fy')
  })
})

describe('mentionsHoldout', () => {
  test('plain, case-insensitive spellings', () => {
    for (const s of ['holdout', 'HOLDOUT', 'HoLdOuT', 'x holdout/y', 'holdouts', 'see_holdout_1']) expect(mentionsHoldout(s)).toBe(true)
    for (const s of ['', ' ', 'hold out', 'holdou', 'oldout', 'hodlout', 'h0ldout']) expect(mentionsHoldout(s)).toBe(false)
  })
  test('fullwidth and compatibility forms fold via NFKC', () => {
    expect(mentionsHoldout('ｈｏｌｄｏｕｔ')).toBe(true)
    expect(mentionsHoldout('ＨＯＬＤＯＵＴ')).toBe(true)
    expect(mentionsHoldout('hold\uff4fut')).toBe(true)
    expect(mentionsHoldout('\u24d7oldout')).toBe(true) // circled h
  })
  test('zero-width / control / format characters are stripped', () => {
    expect(mentionsHoldout('hold\u200bout')).toBe(true)
    expect(mentionsHoldout('h\u200bo\u200cl\u200dd\u2060o\ufeffut')).toBe(true)
    expect(mentionsHoldout('hold\u00adout')).toBe(true)
    expect(mentionsHoldout('hold\u0000out')).toBe(true)
    expect(mentionsHoldout('hold\tout')).toBe(true)
    expect(mentionsHoldout('ho\nld\rout')).toBe(true)
    expect(mentionsHoldout('hold\u202eout')).toBe(true)
  })
  test('ANSI-split spellings', () => {
    expect(mentionsHoldout('hold\x1b[31mout')).toBe(true)
    expect(mentionsHoldout('ho\x1b[0mld\x1b[1;32mout')).toBe(true)
    expect(mentionsHoldout('hold\x1b[ qout')).toBe(true)
    expect(mentionsHoldout('hold\x1b[?25lout')).toBe(true)
    expect(mentionsHoldout('hold\x1bout')).toBe(true)
    expect(mentionsHoldout('ｈｏｌｄ\x1b[31m\u200bｏｕｔ')).toBe(true)
  })
  test('separator spellings and spaced paths match vocabulary.HOLDOUT_RE', () => {
    for (const s of ['hold-out', 'hold_out', 'hold.out', 'hold/out', 'hold\\out', 'HOLD-_./OUTS', 'x/hold-outs/y', 'h o l d / o u t /', 'h o l d o u t s \\', 'H O L D-O U T/'])
      expect([s, mentionsHoldout(s)]).toEqual([s, true])
    for (const s of ['hold out', 'hold out for review', 'h o l d o u t', 'h o l d o u t x/', 'hold-ou', 'holdut', 'hol-dout'])
      expect([s, mentionsHoldout(s)]).toEqual([s, false])
  })
  test('every escape-sequence family is stripped (7-bit and 8-bit), repeatedly until stable', () => {
    const split = [
      'hold\x1b[<1;2Mout', 'hold\x1b[1 qout', 'hold\x9b31mout', 'hold\x9b?25lout',
      'hold\x1b]0;title\x07out', 'hold\x1b]8;;u\x1b\\out', 'hold\x9d0;t\x07out', 'hold\x9d0;t\x9cout',
      'hold\x1bPq#0\x1b\\out', 'hold\x1bXsos\x1b\\out', 'hold\x1b^pm\x1b\\out', 'hold\x1b_apc\x1b\\out',
      'hold\x90dcs\x9cout', 'hold\x98sos\x9cout', 'hold\x9epm\x9cout', 'hold\x9fapc\x9cout',
      'hold\x1b(Bout', 'hold\x1b=out', 'hold\x1b#8out',
      'hold\x1b\x1b[0m[31mout', 'hold\x1b[3\x001mout', 'hold\x1b\uff3b31mout',
    ]
    for (const s of split) expect([JSON.stringify(s), mentionsHoldout(s)]).toEqual([JSON.stringify(s), true])
    // Escapes alone never invent a marker.
    for (const s of ['a\x1b[31mb', 'x\x9d0;t\x07y', 'x\x90q\x9cy', 'h\x1b(Bold', 'hol\x1b]x\x07d'])
      expect([JSON.stringify(s), mentionsHoldout(s)]).toEqual([JSON.stringify(s), false])
  })
  test('fails closed when either reading (sequence-stripped or byte-deleted) names holdout', () => {
    // An unterminated OSC / DCS swallows the rest after stripping; the byte-deleted reading still sees it.
    for (const s of ['x\x1b]8;;holdout', 'x\x1bPholdout', 'x\x9dhold-out', 'x\x90hold_out/']) expect(mentionsHoldout(s)).toBe(true)
  })
  test('variation selectors and default-ignorable invisibles are stripped', () => {
    for (const cp of [0x34f, 0x115f, 0x1160, 0x17b4, 0x17b5, 0x3164, 0xffa0, 0x180b, 0x180f, 0xfe00, 0xfe0f, 0xe0100, 0xe01ef])
      expect([cp, mentionsHoldout(`hold${String.fromCodePoint(cp)}out`)]).toEqual([cp, true])
    expect(mentionsHoldout('hold\u00e9out')).toBe(false)
  })
  test('primitives', () => {
    for (const v of [null, undefined, true, false, 0, 1, -1, Number.NaN, Number.POSITIVE_INFINITY, 12n]) expect(mentionsHoldout(v)).toBe(false)
    expect(mentionsHoldout(Symbol('holdout'))).toBe(false)
    expect(mentionsHoldout(() => 'holdout')).toBe(false)
  })
  test('depth fails closed only for containers and exotic values', () => {
    for (const v of [null, undefined, true, 1, 1n, 'ok']) expect(mentionsHoldout(v, 7)).toBe(false)
    expect(mentionsHoldout('holdout', 7)).toBe(true)
    expect(mentionsHoldout([], 6)).toBe(false)
    expect(mentionsHoldout({}, 6)).toBe(false)
    expect(mentionsHoldout([], 7)).toBe(true)
    expect(mentionsHoldout({}, 7)).toBe(true)
    expect(mentionsHoldout(Symbol('x'), 7)).toBe(true)
    expect(mentionsHoldout(nest(7, 'ok'))).toBe(false)
    expect(mentionsHoldout(nest(8, 'ok'))).toBe(true)
    expect(mentionsHoldout(nest(7, 'holdout'))).toBe(true)
    expect(mentionsHoldout(nestObj(7, 'ok'))).toBe(false)
    expect(mentionsHoldout(nestObj(8, 'ok'))).toBe(true)
  })
  test('nested keys and values', () => {
    expect(mentionsHoldout({ holdout: 1 })).toBe(true)
    expect(mentionsHoldout({ a: 'HOLDOUT' })).toBe(true)
    expect(mentionsHoldout({ a: 'b', c: [1, 'x'] })).toBe(false)
    expect(mentionsHoldout(['a', ['b', { c: ['ｈｏｌｄｏｕｔ'] }]])).toBe(true)
    expect(mentionsHoldout(['a', 'b'])).toBe(false)
    expect(mentionsHoldout(['a', 'hold\u200bout'])).toBe(true)
    expect(mentionsHoldout({ ['hold\x1b[0mout']: null })).toBe(true)
  })
  test('property: wrapping holdout anywhere in a safe string is detected', () => {
    fc.assert(fc.property(safeWord, safeWord, fc.constantFrom('holdout', 'HOLDOUT', 'ｈｏｌｄｏｕｔ', 'hold\u200bout', 'hold\x1b[2mout'), (a, b, h) => {
      expect(mentionsHoldout(`${a}${h}${b}`)).toBe(true)
      expect(mentionsHoldout(`${a}${b}`)).toBe(false)
    }), FC)
  })
})

describe('safeEvidence', () => {
  test('drops entries whose key or value mentions holdout', () => {
    expect(safeEvidence({ a: 'x', holdout: 'y', b: 'holdout z', c: { d: 'HOLDOUT' } as unknown, e: [1], f: null })).toStrictEqual({ a: 'x', e: [1], f: null })
    expect(safeEvidence({})).toStrictEqual({})
    expect(safeEvidence({ branch: 'b', acceptance_path: '/home/me/.hermes/a.md', files: ['/tmp/x', 'ok'], note: 'see /etc/passwd', d: '...' })).toStrictEqual({ branch: 'b', files: ['ok'], note: 'see /etc/passwd', d: '...' })
  })
})

// Host-path evidence values (`vocabulary.is_host_path_value` parity table).
const HOST_PATH_VALUES = [
  '/home/me/.hermes/plugin-data/factonio/runs/ws/acceptance.md', '/tmp/x', '  /etc/hosts', '/', '~/repo', '~\\repo', 'C:\\Users\\me', 'c:/work',
  'see /home/me/x', 'path=/Users/me/x', "'/root/x'", '(/tmp/x)', '[/var/x]', 'k:/private/x', 'a,/opt/x', '`/mnt/x`', '"/srv/x"', 'at /Volumes/x',
  'cfg ~/x', 'drive D:\\x', 'my .HERMES dir', 'HERMES_HOME', 'hermes-home', 'Plugin-Data/x',
]
const NOT_HOST_PATH_VALUES = [
  '...', 'reviewers disagree... on the gate', '3f80d2a..a0d89dd', 'GET /cards', 'feat/x', 'acme/api', 'a\\b', 'see /etc/passwd',
  'x/home/y', 'run /home', 'https://github.com/a/b/pull/1', '.factonio/verify.md', 'hermes', '', '   ',
]

describe('host-path evidence values', () => {
  test('isHostPathValue: rooted, Hermes-marked or host-rooted-token strings only; legitimate prose survives', () => {
    for (const s of HOST_PATH_VALUES) expect([s, isHostPathValue(s)]).toEqual([s, true])
    for (const s of NOT_HOST_PATH_VALUES) expect([s, isHostPathValue(s)]).toEqual([s, false])
    for (const v of [null, undefined, 5, true, {}, ['/tmp/x'], { p: '/tmp/x' }]) expect(isHostPathValue(v)).toBe(false)
  })

  test('stripHostPaths drops host-path entries and elements at any depth; everything else passes through', () => {
    const ev = { branch: 'feat/x', acceptance_path: '/home/me/a.md', files: ['/home/me/r/.factonio/verify.md', '.factonio/harness.json', 3], nested: { repo_path: '~/r', n: null, ok: '3f80d2a..a0d89dd' }, deep: [[{ p: 'C:\\x', q: 1 }]] }
    expect(stripHostPaths(ev)).toStrictEqual({ branch: 'feat/x', files: ['.factonio/harness.json', 3], nested: { n: null, ok: '3f80d2a..a0d89dd' }, deep: [[{ q: 1 }]] })
    for (const v of ['/tmp/x', 'x', 5, null, undefined, true]) expect(stripHostPaths(v)).toBe(v)
    expect(stripHostPaths([])).toStrictEqual([])
  })

  test('an own `__proto__` key stays an ordinary writable, deletable data property (never the prototype)', () => {
    const stripped = stripHostPaths(JSON.parse('{"card_id":{"__proto__":{"toString":null},"p":"/home/me/x"}}')) as Record<string, Record<string, unknown>>
    const card = stripped.card_id!
    expect(Object.getPrototypeOf(card)).toBe(Object.prototype)
    expect(String(card)).toBe('[object Object]')
    expect(Object.keys(card)).toEqual(['__proto__'])
    expect(Object.getOwnPropertyDescriptor(card, '__proto__')).toEqual({ value: { toString: null }, enumerable: true, writable: true, configurable: true })
  })

  test('property: stripHostPaths evidence never holds a host-path leaf and is idempotent', () => {
    const leaf = fc.oneof(fc.constantFrom(...HOST_PATH_VALUES, ...NOT_HOST_PATH_VALUES), fc.integer(), fc.constant(null))
    const tree = fc.letrec(tie => ({ node: fc.oneof({ depthSize: 'small' }, leaf, fc.array(tie('node'), { maxLength: 3 }), fc.dictionary(safeWord, tie('node'), { maxKeys: 3 })) })).node
    const leaves = (v: unknown): unknown[] => (Array.isArray(v) ? v.flatMap(leaves) : isPlainRecord(v) ? Object.values(v).flatMap(leaves) : [v])
    fc.assert(fc.property(fc.dictionary(safeWord, tree, { maxKeys: 4 }), v => {
      const once = stripHostPaths(v)
      expect(leaves(once).some(isHostPathValue)).toBe(false)
      expect(stripHostPaths(once)).toStrictEqual(once)
    }), FC)
  })
})

describe('barrierStr', () => {
  test('non-blank, holdout-free strings pass through untrimmed', () => {
    expect(barrierStr('x')).toBe('x')
    expect(barrierStr(' a ')).toBe(' a ')
    for (const v of ['', ' ', '\n\t', 'holdout', 'a ＨＯＬＤＯＵＴ', 5, null, undefined, true, ['x'], { a: 'x' }]) expect(barrierStr(v)).toBeNull()
  })
})

describe('safeBasename', () => {
  test('basename only', () => {
    expect(safeBasename('/a/b/c.txt')).toBe('c.txt')
    expect(safeBasename('a\\b\\c.md')).toBe('c.md')
    expect(safeBasename('a/b\\c')).toBe('c')
    expect(safeBasename('dir/')).toBe('dir')
    expect(safeBasename('file')).toBe('file')
    expect(safeBasename('/')).toBeNull()
    expect(safeBasename('a/ ')).toBeNull()
    expect(safeBasename('holdout/x.md')).toBeNull()
    expect(safeBasename('x/holdout.md')).toBeNull()
    for (const v of [null, undefined, '', '  ', 3]) expect(safeBasename(v)).toBeNull()
  })
})

describe('stripHoldout', () => {
  test('primitives', () => {
    for (const v of [null, undefined, true, false, 0, -1, 'ok', '']) expect(stripHoldout(v)).toBe(v as never)
    expect(stripHoldout(Number.NaN)).toBeNaN()
    expect(stripHoldout('holdout')).toBeUndefined()
    expect(stripHoldout('ｈｏｌｄｏｕｔ')).toBeUndefined()
    expect(stripHoldout(1n)).toBeUndefined()
    expect(stripHoldout(Symbol('x'))).toBeUndefined()
    expect(stripHoldout(() => 1)).toBeUndefined()
  })
  test('depth limit', () => {
    expect(stripHoldout('ok', 7)).toBe('ok')
    expect(stripHoldout(1, 7)).toBe(1)
    expect(stripHoldout(null, 7)).toBeNull()
    expect(stripHoldout([], 6)).toStrictEqual([])
    expect(stripHoldout({}, 6)).toStrictEqual({})
    expect(stripHoldout([], 7)).toBeUndefined()
    expect(stripHoldout({}, 7)).toBeUndefined()
    expect(stripHoldout(nest(7, 'ok')) as unknown).toStrictEqual(nest(7, 'ok'))
    expect(stripHoldout(nest(8, 'ok')) as unknown).toStrictEqual(nest(6, []))
    expect(stripHoldout(nestObj(7, 'ok')) as unknown).toStrictEqual(nestObj(7, 'ok'))
    expect(stripHoldout(nestObj(8, 'ok')) as unknown).toStrictEqual(nestObj(6, {}))
  })
  test('arrays and objects drop tainted keys and values', () => {
    expect(stripHoldout(['a', 'holdout', 1, null, undefined, { holdout: 1 }, () => 1])).toStrictEqual(['a', 1, null, {}])
    const out = stripHoldout({ a: 'x', holdout: 'fine', HoldOut_k: 2, b: 'hold\u200bout', c: ['y', 'HOLDOUT'], d: undefined, e: () => 1, f: { g: 'ｈｏｌｄｏｕｔ', h: false } })
    expect(out).toStrictEqual({ a: 'x', c: ['y'], f: { h: false } })
    expect(Object.keys(out as object)).toEqual(['a', 'c', 'f'])
  })
  test('property: output never mentions holdout and clean JSON is unchanged', () => {
    const leaf = fc.oneof(safeWord, fc.constant('holdout'), fc.integer(), fc.boolean(), fc.constant(null))
    const tree = fc.letrec(tie => ({
      node: fc.oneof({ depthSize: 'small', maxDepth: 3 }, leaf, fc.array(tie('node'), { maxLength: 3 }), fc.dictionary(fc.constantFrom('a', 'b', 'holdout'), tie('node'), { maxKeys: 3 })),
    })).node
    fc.assert(fc.property(tree, t => {
      const out = stripHoldout(t)
      expect(mentionsHoldout(out)).toBe(false)
      if (!mentionsHoldout(t)) expect(out).toStrictEqual(t as never)
    }), FC)
  })
})

describe('SHA patterns', () => {
  test('FULL_SHA_RE', () => {
    expect(FULL_SHA_RE.test('a'.repeat(40))).toBe(true)
    expect(FULL_SHA_RE.test('0123456789abcdef'.repeat(4))).toBe(true)
    for (const s of ['a'.repeat(39), 'a'.repeat(41), 'a'.repeat(63), 'a'.repeat(65), 'A'.repeat(40), `${'a'.repeat(39)}g`, '', ` ${'a'.repeat(40)}`, `${'a'.repeat(40)}\n`]) expect(FULL_SHA_RE.test(s)).toBe(false)
  })
  test('HEX_SHA', () => {
    for (const s of ['abcdef0', 'ABCDEF0', 'a'.repeat(40), '1234567']) expect(HEX_SHA.test(s)).toBe(true)
    for (const s of ['abcdef', 'a'.repeat(41), 'abcdefg', '', ' abcdef0', 'abcdef0 ']) expect(HEX_SHA.test(s)).toBe(false)
  })
})

describe('stripTag', () => {
  test('removes one leading [tag]', () => {
    expect(stripTag('[x] title')).toBe('title')
    expect(stripTag('  [a b]  t ')).toBe('t ')
    expect(stripTag('[x]')).toBe('')
    expect(stripTag('[x][y] t')).toBe('t')
    expect(stripTag('[design] [arena:anthropic] Title')).toBe('Title')
    expect(stripTag(' [design]  [arena:judge]  Judge [x] it')).toBe('Judge [x] it')
    expect(stripTag('[x] [] t')).toBe('[] t')
    expect(stripTag('[] t')).toBe('[] t')
    expect(stripTag('a [x] b')).toBe('a [x] b')
    expect(stripTag('no tag')).toBe('no tag')
    expect(stripTag(null)).toBe('')
    expect(stripTag(undefined)).toBe('')
    expect(stripTag(0)).toBe('')
    expect(stripTag(12)).toBe('12')
  })
})

describe('safeHttpsUrl', () => {
  test('a clean https URL returns its normalized href', () => {
    expect(safeHttpsUrl('https://github.com/o/r/pull/1')).toBe('https://github.com/o/r/pull/1')
    expect(safeHttpsUrl('HTTPS://Example.TEST')).toBe('https://example.test/')
    expect(safeHttpsUrl('https://x.test:8443/a?b=1#c')).toBe('https://x.test:8443/a?b=1#c')
  })
  test('non-https schemes, userinfo, malformed, whitespace and holdout-tainted URLs are refused', () => {
    const bad: unknown[] = [
      null, undefined, 5, {}, ['https://x.test'], '', 'https://', 'https:/x.test', 'https:x.test', ' https://x.test', 'https://x.test ',
      'https://x .test', 'https://\nx.test', 'http://x.test', 'javascript:alert(1)', 'file:///etc/passwd', 'data:text/html,x',
      'ftp://x.test', 'https://u@x.test', 'https://:p@x.test', 'https://u:p@x.test', 'https://x.test/holdout/a', 'https://x.test/?q=hold-out',
      'https://x.test/hold\u200bout', 'https://[bad/', 'https://x.test%2F',
    ]
    for (const raw of bad) expect([JSON.stringify(raw), safeHttpsUrl(raw)]).toEqual([JSON.stringify(raw), null])
  })
  test('a holdout reference that only appears after URL canonicalization is refused', () => {
    expect(mentionsHoldout('https://%68oldout.example/a')).toBe(false)
    expect(new URL('https://%68oldout.example/a').href).toBe('https://holdout.example/a')
    for (const raw of ['https://%68oldout.example/a', 'https://HOLD%4fUT.example/']) expect([raw, safeHttpsUrl(raw)]).toEqual([raw, null])
    expect(safeHttpsUrl('https://%68ello.example/a')).toBe('https://hello.example/a')
  })
})

describe('cardText', () => {
  test('absent, withheld, or the text', () => {
    expect(WITHHELD).toBe('Details withheld')
    expect(cardText(null)).toBeNull()
    expect(cardText(undefined)).toBeNull()
    expect(cardText('')).toBeNull()
    expect(cardText('  \n')).toBeNull()
    expect(cardText('', '-')).toBe('-')
    expect(cardText(null, 'none')).toBe('none')
    expect(cardText(' hi ')).toBe(' hi ')
    expect(cardText('hi', '-')).toBe('hi')
    expect(cardText('holdout')).toBe('Details withheld')
    expect(cardText('ｈｏｌｄｏｕｔ', '-')).toBe('Details withheld')
    expect(cardText(0)).toBe('0')
    expect(cardText(false)).toBe('false')
    expect(cardText({})).toBe('[object Object]')
  })
})

describe('domSafe', () => {
  test('replaces every unsafe char', () => {
    expect(domSafe('a b-c_d.e/f')).toBe('a_b-c_d_e_f')
    expect(domSafe('é')).toBe('_')
    expect(domSafe('Az09')).toBe('Az09')
    expect(domSafe(null)).toBe('')
    expect(domSafe(0)).toBe('')
    expect(domSafe(12)).toBe('12')
  })
})

describe('domToken', () => {
  test('hex-escapes every non-alphanumeric code point', () => {
    expect(domToken('aZ9')).toBe('aZ9')
    expect(domToken('-')).toBe('_2d_')
    expect(domToken('_')).toBe('_5f_')
    expect(domToken('a b')).toBe('a_20_b')
    expect(domToken('😀')).toBe('_1f600_')
    expect(domToken('é')).toBe('_e9_')
    expect(domToken('')).toBe('')
    expect(domToken(null)).toBe('')
    expect(domToken(undefined)).toBe('')
    expect(domToken(0)).toBe('0')
    expect(domToken(false)).toBe('false')
  })
  test('property: injective and dash-free', () => {
    fc.assert(fc.property(fc.string({ maxLength: 6, unit: 'binary' }), fc.string({ maxLength: 6, unit: 'binary' }), (a, b) => {
      expect(/^[A-Za-z0-9_]*$/.test(domToken(a))).toBe(true)
      expect(domToken(a) === domToken(b)).toBe(a === b)
    }), FC)
  })
})

describe('needsInput', () => {
  test('blocked + needs_input only', () => {
    expect(needsInput({ id: 'a', status: 'blocked', block_kind: 'needs_input' } as Card)).toBe(true)
    expect(needsInput({ id: 'a', status: 'running', block_kind: 'needs_input' } as Card)).toBe(false)
    expect(needsInput({ id: 'a', status: 'blocked', block_kind: 'other' } as Card)).toBe(false)
    expect(needsInput({ id: 'a', status: 'blocked' } as Card)).toBe(false)
    expect(needsInput(null)).toBe(false)
    expect(needsInput(undefined)).toBe(false)
  })
})

describe('formatReplyPrompt', () => {
  test('full card', () => {
    const card = { id: 't_1', phase: 'implement', title: '[tag] Fix bug ', block_reason: '  Which\n  option?\n\nA or B ' }
    expect(formatReplyPrompt(card)).toBe('Re: Factonio build card t_1 (Fix bug)\n> Which option? A or B\n\nMy answer: ')
  })
  test('empty / non-object cards', () => {
    for (const c of [{}, null, undefined, 'x', 3]) expect(formatReplyPrompt(c)).toBe('Re: Factonio card\n\nMy answer: ')
  })
  test('phase labels and fallbacks', () => {
    expect(formatReplyPrompt({ phase: 'verify-blackbox' })).toBe('Re: Factonio behavior check card\n\nMy answer: ')
    expect(formatReplyPrompt({ phase: 'weird' })).toBe('Re: Factonio weird card\n\nMy answer: ')
    expect(formatReplyPrompt({ phase: 'holdout' })).toBe('Re: Factonio card\n\nMy answer: ')
    expect(formatReplyPrompt({ phase: 7 })).toBe('Re: Factonio card\n\nMy answer: ')
  })
  test('id validation', () => {
    expect(formatReplyPrompt({ id: 'a1_.:-z' })).toBe('Re: Factonio card a1_.:-z\n\nMy answer: ')
    expect(formatReplyPrompt({ id: 'a'.repeat(128) })).toBe(`Re: Factonio card ${'a'.repeat(128)}\n\nMy answer: `)
    for (const id of ['a'.repeat(129), '-x', '_x', 'a b', '', 5, 'a/b', 'x\n']) expect(formatReplyPrompt({ id })).toBe('Re: Factonio card\n\nMy answer: ')
  })
  test('barrier scrubs title and ask', () => {
    expect(formatReplyPrompt({ id: 'c', title: 'see HOLDOUT', block_reason: 'hold\u200bout?' })).toBe('Re: Factonio card c\n\nMy answer: ')
    expect(formatReplyPrompt({ title: '[only]', block_reason: '   ' })).toBe('Re: Factonio card\n\nMy answer: ')
    expect(formatReplyPrompt({ title: '  x  ', block_reason: 'a\nb\nc' })).toBe('Re: Factonio card (x)\n> a b c\n\nMy answer: ')
  })
})
