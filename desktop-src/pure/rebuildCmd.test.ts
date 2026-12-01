import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { RebuildCommandParse } from '../types/domain'
import { formatRebuildCommand, parseRebuildCommand, sameDraftValue } from './rebuildCmd'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 5521, numRuns: 200 } as const

const ok = (argv: string[] | null): RebuildCommandParse => ({ ok: true, argv })
const err = (error: string): RebuildCommandParse => ({ ok: false, error })
const BLANK = 'Arguments can’t be blank.'
const CHARS = 'Command has invalid characters.'
const SPACES = 'The program can’t start or end with spaces.'
const DASH = 'The program can’t start with “-”.'

// Oracle: `[hex(i) for i in range(0x110000) if chr(i).isspace()]` (Python 3); U+FEFF is not in it.
const PY_SPACE = [0x9, 0xa, 0xb, 0xc, 0xd, 0x1c, 0x1d, 0x1e, 0x1f, 0x20, 0x85, 0xa0, 0x1680, 0x2000, 0x2001, 0x2002,
  0x2003, 0x2004, 0x2005, 0x2006, 0x2007, 0x2008, 0x2009, 0x200a, 0x2028, 0x2029, 0x202f, 0x205f, 0x3000].map(c => String.fromCodePoint(c))
const isCc = (ch: string) => { const c = ch.codePointAt(0) ?? 0; return c < 0x20 || (c >= 0x7f && c <= 0x9f) }
const pyStrip = (s: string) => {
  const cps = [...s]
  while (cps.length && PY_SPACE.includes(cps[0] ?? '')) cps.shift()
  while (cps.length && PY_SPACE.includes(cps.at(-1) ?? '')) cps.pop()
  return cps.join('')
}

describe('formatRebuildCommand', () => {
  test('safe tokens verbatim, others single-quoted like shlex.join', () => {
    expect(formatRebuildCommand(['bun', 'run', 'build:desktop'])).toBe('bun run build:desktop')
    expect(formatRebuildCommand(['A-z0_9@%+=:,./-'])).toBe('A-z0_9@%+=:,./-')
    expect(formatRebuildCommand(['make', 'a b'])).toBe("make 'a b'")
    expect(formatRebuildCommand(['echo', "it's"])).toBe("echo 'it'\\''s'")
    expect(formatRebuildCommand(['echo', '$HOME', 'a"b', 'x\\y', '*', 'é'])).toBe("echo '$HOME' 'a\"b' 'x\\y' '*' 'é'")
    expect(formatRebuildCommand(['x', ' -a'])).toBe("x ' -a'")
  })
  test('unset or malformed argv formats as empty', () => {
    for (const v of [null, undefined, [], 'bun run', 7, {}, [1], ['bun', 2], [''], ['bun', ' '], ['-x'], [' bun'], ['bun '], ['bun', 'a\nb'], ['b\u0000'], ['b\u007f'], ['b\u009f'], ['b\ud800']]) {
      expect(formatRebuildCommand(v)).toBe('')
    }
  })
  test('allowed boundary characters', () => {
    expect(formatRebuildCommand(['b\u00a0x'])).toBe("'b\u00a0x'")
    expect(formatRebuildCommand(['b\u001fx'])).toBe('')
    expect(formatRebuildCommand(['b\u0020x'])).toBe("'b x'")
    expect(formatRebuildCommand(['b\u007ex'])).toBe("'b~x'")
    expect(formatRebuildCommand(['b\u0080x'])).toBe('')
    expect(formatRebuildCommand(['b\u00a0'])).toBe('')
    expect(formatRebuildCommand(['b\ud7ffx'])).toBe("'b\ud7ffx'")
    expect(formatRebuildCommand(['b\udfff'])).toBe('')
    expect(formatRebuildCommand(['b\ue000x'])).toBe("'b\ue000x'")
    expect(formatRebuildCommand(['go', '🚀'])).toBe("go '🚀'")
    expect(formatRebuildCommand(['x', '-a', 'b '])).toBe("x -a 'b '")
  })
})

describe('parseRebuildCommand', () => {
  test('empty or whitespace-only clears', () => {
    for (const v of [undefined, null, '', '   ', '\t \t', '\n']) expect(parseRebuildCommand(v)).toEqual(ok(null))
  })
  test('non-text input is rejected', () => {
    for (const v of [7, false, ['bun'], {}]) expect(parseRebuildCommand(v)).toEqual(err('Command must be text.'))
  })
  test('tokenizes like a POSIX shell without expansion', () => {
    expect(parseRebuildCommand('bun run build:desktop')).toEqual(ok(['bun', 'run', 'build:desktop']))
    expect(parseRebuildCommand('  bun \t run  ')).toEqual(ok(['bun', 'run']))
    expect(parseRebuildCommand("make 'a b' \"c d\"")).toEqual(ok(['make', 'a b', 'c d']))
    expect(parseRebuildCommand('make --flag="a b"x')).toEqual(ok(['make', '--flag=a bx']))
    expect(parseRebuildCommand("echo 'it'\\''s'")).toEqual(ok(['echo', "it's"]))
    expect(parseRebuildCommand('echo "a\\"b" "c\\\\d" "e\\nf" \'g\\h\'')).toEqual(ok(['echo', 'a"b', 'c\\d', 'e\\nf', 'g\\h']))
    expect(parseRebuildCommand('echo a\\ b \\"c \\\\')).toEqual(ok(['echo', 'a b', '"c', '\\']))
    expect(parseRebuildCommand('echo $HOME *')).toEqual(ok(['echo', '$HOME', '*']))
    expect(parseRebuildCommand('go 🚀')).toEqual(ok(['go', '🚀']))
    expect(parseRebuildCommand('x -a')).toEqual(ok(['x', '-a']))
    expect(parseRebuildCommand('"b"')).toEqual(ok(['b']))
  })
  test('syntax errors', () => {
    expect(parseRebuildCommand("make 'a b")).toEqual(err('Unclosed single quote.'))
    expect(parseRebuildCommand("make '")).toEqual(err('Unclosed single quote.'))
    expect(parseRebuildCommand('make "a b')).toEqual(err('Unclosed double quote.'))
    expect(parseRebuildCommand('make "a\\"')).toEqual(err('Unclosed double quote.'))
    expect(parseRebuildCommand('make "a\\')).toEqual(err('Unclosed double quote.'))
    expect(parseRebuildCommand('make "')).toEqual(err('Unclosed double quote.'))
    expect(parseRebuildCommand('make \\')).toEqual(err('Trailing backslash.'))
  })
  test('argv rules mirror strict_generated_rebuild_command', () => {
    expect(parseRebuildCommand('make ""')).toEqual(err(BLANK))
    expect(parseRebuildCommand("'' make")).toEqual(err(BLANK))
    expect(parseRebuildCommand('make "  "')).toEqual(err(BLANK))
    expect(parseRebuildCommand('make a\u0001b')).toEqual(err(CHARS))
    expect(parseRebuildCommand('make "a\nb"')).toEqual(err(CHARS))
    expect(parseRebuildCommand('make a\u0085')).toEqual(err(CHARS))
    expect(parseRebuildCommand('make \ud83d')).toEqual(err(CHARS))
    expect(parseRebuildCommand('-make')).toEqual(err(DASH))
    expect(parseRebuildCommand('"-make" x')).toEqual(err(DASH))
    expect(parseRebuildCommand('" make"')).toEqual(err(SPACES))
    expect(parseRebuildCommand("'make ' x")).toEqual(err(SPACES))
    expect(parseRebuildCommand('" -make"')).toEqual(err(SPACES))
    expect(parseRebuildCommand('"-" ""')).toEqual(err(BLANK))
    expect(parseRebuildCommand('"\u0001-" " x"')).toEqual(err(CHARS))
  })
  test('property: format then parse round-trips every valid argv', () => {
    const tok = fc.string({ unit: fc.constantFrom('a', 'Z', '0', '-', ' ', "'", '"', '\\', '$', '=', '🚀', 'é', '\t', '\ufeff', '\u00a0'), minLength: 1, maxLength: 6 })
    fc.assert(fc.property(fc.array(tok, { minLength: 1, maxLength: 4 }), argv => {
      const line = formatRebuildCommand(argv)
      const back = parseRebuildCommand(line)
      if (!line) return !back.ok || back.argv === null || !argv.every(a => pyStrip(a)) || argv[0] !== pyStrip(argv[0] ?? '') || argv[0]?.startsWith('-')
      return back.ok && sameDraftValue(back.argv, argv) && formatRebuildCommand(back.argv) === line
    }), FC)
  })
  test('property: a parsed argv always formats non-empty and re-parses identically', () => {
    const text = fc.string({ unit: fc.constantFrom('a', 'b', ' ', '\t', "'", '"', '\\', '-', '\u0001', '🚀'), maxLength: 12 })
    fc.assert(fc.property(text, s => {
      const r = parseRebuildCommand(s)
      if (!r.ok || r.argv === null) return true
      const again = parseRebuildCommand(formatRebuildCommand(r.argv))
      return again.ok && sameDraftValue(again.argv, r.argv)
    }), FC)
  })
})

describe('Python str.strip() whitespace parity', () => {
  test('U+FEFF is argument data, not whitespace', () => {
    expect(formatRebuildCommand(['printf', '\ufeff'])).toBe("printf '\ufeff'")
    expect(parseRebuildCommand(formatRebuildCommand(['printf', '\ufeff']))).toEqual(ok(['printf', '\ufeff']))
    expect(parseRebuildCommand('printf "\ufeff"')).toEqual(ok(['printf', '\ufeff']))
    expect(parseRebuildCommand('\ufeff')).toEqual(ok(['\ufeff']))
    expect(parseRebuildCommand('"\ufefffoo"')).toEqual(ok(['\ufefffoo']))
    expect(formatRebuildCommand(['\ufeff'])).toBe("'\ufeff'")
    expect(formatRebuildCommand(['b\ufeff', '\ufeffx'])).toBe("'b\ufeff' '\ufeffx'")
  })
  test('every Python whitespace code point blanks, clears and rejects program edges', () => {
    for (const w of PY_SPACE) {
      expect(parseRebuildCommand(w)).toEqual(ok(null))
      expect(parseRebuildCommand(`make "${w}${w}"`)).toEqual(err(BLANK))
      expect(formatRebuildCommand(['x', w])).toBe('')
      const edge = isCc(w) ? CHARS : SPACES
      expect(parseRebuildCommand(`"${w}make"`)).toEqual(err(edge))
      expect(parseRebuildCommand(`"make${w}"`)).toEqual(err(edge))
      expect(formatRebuildCommand([`b${w}x`])).toBe(isCc(w) ? '' : `'b${w}x'`)
    }
  })
  test('neighbouring non-whitespace code points are data', () => {
    for (const n of ['\ufeff', '\u200b', '\u1fff', '\u2027', '\u202a', '\u205e', '\u3001', '\u1681', '\u00a1', '!', '\u0084']) {
      const r = isCc(n) ? err(CHARS) : ok([n])
      expect(parseRebuildCommand(`"${n}"`)).toEqual(r)
      expect(parseRebuildCommand(`"${n}make"`)).toEqual(isCc(n) ? err(CHARS) : ok([`${n}make`]))
      expect(parseRebuildCommand(`make "${n}"`)).toEqual(isCc(n) ? err(CHARS) : ok(['make', n]))
    }
  })
  test('NBSP stays Python whitespace', () => {
    expect(parseRebuildCommand('\u00a0')).toEqual(ok(null))
    expect(parseRebuildCommand('make "\u00a0"')).toEqual(err(BLANK))
    expect(parseRebuildCommand('"\u00a0make"')).toEqual(err(SPACES))
    expect(formatRebuildCommand(['\u00a0make'])).toBe('')
    expect(formatRebuildCommand(['make', '\u00a0'])).toBe('')
  })
})

describe('sameDraftValue', () => {
  test('element-wise for arrays, strict otherwise', () => {
    expect(sameDraftValue(['a', 'b'], ['a', 'b'])).toBe(true)
    expect(sameDraftValue([], [])).toBe(true)
    expect(sameDraftValue(['a'], ['a', 'b'])).toBe(false)
    expect(sameDraftValue(['a', 'b'], ['a'])).toBe(false)
    expect(sameDraftValue(['a', 'b'], ['a', 'c'])).toBe(false)
    expect(sameDraftValue(['a'], 'a')).toBe(false)
    expect(sameDraftValue('a', ['a'])).toBe(false)
    expect(sameDraftValue(null, null)).toBe(true)
    expect(sameDraftValue(null, [])).toBe(false)
    expect(sameDraftValue('7', '7')).toBe(true)
    expect(sameDraftValue('7', 7)).toBe(false)
  })
})
