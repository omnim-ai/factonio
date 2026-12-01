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
    expect(parseRebuildCommand('make \u0085')).toEqual(err(CHARS))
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
    const tok = fc.string({ unit: fc.constantFrom('a', 'Z', '0', '-', ' ', "'", '"', '\\', '$', '=', '🚀', 'é', '\t'), minLength: 1, maxLength: 6 })
    fc.assert(fc.property(fc.array(tok, { minLength: 1, maxLength: 4 }), argv => {
      const line = formatRebuildCommand(argv)
      const back = parseRebuildCommand(line)
      if (!line) return !back.ok || back.argv === null || !argv.every(a => a.trim()) || argv[0] !== argv[0]?.trim() || argv[0]?.startsWith('-')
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
