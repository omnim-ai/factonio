import type { RebuildCommandParse } from '../types/domain'

// Per-repository `generated_rebuild_command`: an argv run without a shell. The editor shows it as
// POSIX-shell-like text (`shlex.join`) and parses it back; validation mirrors the backend
// `strict_generated_rebuild_command` contract.

const SAFE_TOKEN = /^[A-Za-z0-9_@%+=:,./-]+$/

const quote = (a: string) => (SAFE_TOKEN.test(a) ? a : `'${a.replaceAll("'", "'\\''")}'`)

// Python `str.isspace()` code points (what `str.strip()` removes). Unlike JS `trim()` this keeps
// U+FEFF and includes U+001C..U+001F and U+0085, so blankness matches the backend.
const PY_SPACE = '[\\t-\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]'
const PY_BLANK = new RegExp(`^${PY_SPACE}*$`)
const PY_EDGE_SPACE = new RegExp(`^${PY_SPACE}|${PY_SPACE}$`)

// Unicode Cc (C0, DEL, C1) and Cs (lone surrogates), checked per code point so astral chars pass.
function badCodePoint(ch: string) {
  const c = ch.codePointAt(0) ?? 0
  return c < 32 || (c >= 0x7f && c <= 0x9f) || (c >= 0xd800 && c <= 0xdfff)
}

function argvError(argv: readonly string[]): string | null {
  if (argv.some(a => PY_BLANK.test(a))) return 'Arguments can’t be blank.'
  if (argv.some(a => [...a].some(badCodePoint))) return 'Command has invalid characters.'
  const program = argv[0] ?? ''
  if (PY_EDGE_SPACE.test(program)) return 'The program can’t start or end with spaces.'
  if (program.startsWith('-')) return 'The program can’t start with “-”.'
  return null
}

const isArgv = (v: unknown): v is string[] => Array.isArray(v) && v.length > 0 && v.every(a => typeof a === 'string') && !argvError(v)

/** A valid argv as one shell-quoted line; '' for unset or malformed values. */
export function formatRebuildCommand(argv: unknown): string {
  return isArgv(argv) ? argv.map(quote).join(' ') : ''
}

// Lexer state: `mode` is the open quote or pending backslash ('' outside quotes); `open` marks a
// started token, so a quoted empty segment (`""`) is a blank argument rather than dropped.
type Mode = '' | "'" | '"' | '\\' | '"\\'

interface Lexer { argv: string[]; cur: string; open: boolean; mode: Mode }

function plain(t: Lexer, ch: string) {
  if (ch === ' ' || ch === '\t') {
    if (t.open) t.argv.push(t.cur)
    t.cur = ''
    t.open = false
    return
  }
  t.open = true
  if (ch === "'" || ch === '"' || ch === '\\') t.mode = ch
  else t.cur += ch
}

// One code point per step, so every mutation of the lexer still terminates.
const STEP: Readonly<Record<Mode, (t: Lexer, ch: string) => void>> = {
  '': plain,
  "'": (t, ch) => { if (ch === "'") t.mode = ''; else t.cur += ch },
  '"': (t, ch) => { if (ch === '"') t.mode = ''; else if (ch === '\\') t.mode = '"\\'; else t.cur += ch },
  '\\': (t, ch) => { t.cur += ch; t.mode = '' },
  // Inside double quotes only `\"` and `\\` are escapes; any other backslash is literal.
  '"\\': (t, ch) => { t.cur += ch === '"' || ch === '\\' ? ch : `\\${ch}`; t.mode = '"' }
}

const UNCLOSED: Readonly<Record<Mode, string>> = {
  '': '', "'": 'Unclosed single quote.', '"': 'Unclosed double quote.', '"\\': 'Unclosed double quote.', '\\': 'Trailing backslash.'
}

// POSIX-shell-like split without expansion: unquoted spaces and tabs separate tokens and
// adjacent segments concatenate (`--flag="a b"`).
function tokenize(s: string): { argv: string[] } | { error: string } {
  const t: Lexer = { argv: [], cur: '', open: false, mode: '' }
  for (const ch of s) STEP[t.mode](t, ch)
  if (t.mode) return { error: UNCLOSED[t.mode] }
  plain(t, ' ')
  return { argv: t.argv }
}

/** Parse editor text into an argv: empty or whitespace-only clears (`argv: null`). */
export function parseRebuildCommand(input: unknown): RebuildCommandParse {
  const s = input ?? ''
  if (typeof s !== 'string') return { ok: false, error: 'Command must be text.' }
  if (PY_BLANK.test(s)) return { ok: true, argv: null }
  const t = tokenize(s)
  if ('error' in t) return { ok: false, error: t.error }
  const error = argvError(t.argv)
  return error ? { ok: false, error } : { ok: true, argv: t.argv }
}

/** Draft value equality: element-wise for string arrays, `===` otherwise. */
export function sameDraftValue(a: unknown, b: unknown): boolean {
  if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((x, i) => x === b[i])
  return a === b
}
