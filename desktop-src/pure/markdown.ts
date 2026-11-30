import type { InlineToken, MarkdownBlock, ReportView } from '../types/domain'
import { isPlainRecord, mentionsHoldout } from './barrier'
import { fmtTrailClock, utf8Bytes } from './formatters'

const MD_LIST_RE = /^\s*([-*+]|\d+[.)])\s+/

const MD_TABLE_SEP_RE = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/

const MD_INLINE_RE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\*[^*\s][^*\n]*\*)|(\[[^\]\n]+\]\([^)\s]+\))/g

// Only absolute https:// URLs become links; javascript:, data:, relative and file paths stay text.
export function safeMarkdownHref(raw: unknown) {
  const s = String(raw ?? '').trim()
  if (!/^https:\/\/[^\s"'<>\\`]+$/i.test(s) || mentionsHoldout(s)) return null
  try {
    const u = new URL(s)
    return u.protocol === 'https:' && u.hostname && !u.username && !u.password ? u.href : null
  } catch {
    return null
  }
}

function inlineToken(m: RegExpExecArray): InlineToken {
  const t = m[0]
  if (m[1]) return { type: 'code', text: t.slice(1, -1) }
  if (m[2]) return { type: 'strong', text: t.slice(2, -2) }
  if (m[3]) return { type: 'em', text: t.slice(1, -1) }
  const lm = /^\[([^\]]+)\]\(([^)\s]+)\)$/.exec(t)
  const href = lm ? safeMarkdownHref(lm[2]) : null
  return href ? { type: 'link', text: lm![1]!, href } : { type: 'text', text: t }
}

// Inline tokens: text | code | strong | em | link (https only). Never HTML.
export function parseInlineMarkdown(text: unknown): InlineToken[] {
  const s = String(text ?? '')
  const re = new RegExp(MD_INLINE_RE.source, 'g')
  const out: InlineToken[] = []
  let last = 0
  let m: RegExpExecArray | null
  while ((m = re.exec(s))) {
    if (m.index > last) out.push({ type: 'text', text: s.slice(last, m.index) })
    out.push(inlineToken(m))
    last = re.lastIndex
  }
  if (last < s.length) out.push({ type: 'text', text: s.slice(last) })
  return out
}

// --- block parser: each `md*Block` reads the block starting at line `i` and returns the next line ---

interface MdBlockAt {
  block: MarkdownBlock
  next: number
}

function mdTableCells(row: string) {
  let t = row.trim()
  if (t.startsWith('|')) t = t.slice(1)
  if (t.endsWith('|')) t = t.slice(0, -1)
  return t.split('|').map(c => c.trim())
}

const mdTableAt = (lines: string[], i: number) => lines[i]!.includes('|') && i + 1 < lines.length && lines[i + 1]!.includes('|') && lines[i + 1]!.includes('-') && MD_TABLE_SEP_RE.test(lines[i + 1]!)

const mdStartsBlock = (lines: string[], i: number) => /^\s*(```|~~~|#{1,6}\s|>)/.test(lines[i]!) || MD_LIST_RE.test(lines[i]!) || mdTableAt(lines, i)

function mdFenceBlock(lines: string[], start: number, fence: RegExpExecArray): MdBlockAt {
  const buf = []
  let i = start + 1
  while (i < lines.length && !lines[i]!.trim().startsWith(fence[1]!)) buf.push(lines[i++]!)
  i++
  return { block: { type: 'code', lang: fence[2] || null, text: buf.join('\n') }, next: i }
}

function mdQuoteBlock(lines: string[], start: number): MdBlockAt {
  const buf = []
  let i = start
  while (i < lines.length && /^\s*>/.test(lines[i]!)) buf.push(lines[i++]!.replace(/^\s*>\s?/, ''))
  return { block: { type: 'quote', text: buf.join(' ').trim() }, next: i }
}

function mdListBlock(lines: string[], start: number): MdBlockAt {
  const ordered = /^\s*\d/.test(lines[start]!)
  const items = []
  let i = start
  while (i < lines.length && MD_LIST_RE.test(lines[i]!) && /^\s*\d/.test(lines[i]!) === ordered) items.push(lines[i++]!.replace(MD_LIST_RE, ''))
  return { block: { type: 'list', ordered, items }, next: i }
}

function mdTableBlock(lines: string[], start: number): MdBlockAt {
  const head = mdTableCells(lines[start]!)
  let i = start + 2
  const rows = []
  while (i < lines.length && lines[i]!.trim() && lines[i]!.includes('|')) rows.push(mdTableCells(lines[i++]!))
  return { block: { type: 'table', head, rows }, next: i }
}

function mdParagraphBlock(lines: string[], start: number): MdBlockAt {
  const buf = [lines[start]!.trim()]
  let i = start + 1
  while (i < lines.length && lines[i]!.trim() && !mdStartsBlock(lines, i)) buf.push(lines[i++]!.trim())
  return { block: { type: 'paragraph', text: buf.join(' ') }, next: i }
}

// One block starting at the non-blank line `i`.
function mdBlockAt(lines: string[], i: number): MdBlockAt {
  const l = lines[i]!
  const fence = /^\s*(```|~~~)\s*([A-Za-z0-9_+-]*)/.exec(l)
  if (fence) return mdFenceBlock(lines, i, fence)
  const h = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(l)
  if (h) return { block: { type: 'heading', level: Math.min(h[1]!.length, 4), text: h[2]! }, next: i + 1 }
  if (/^\s*>/.test(l)) return mdQuoteBlock(lines, i)
  if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(l)) return { block: { type: 'rule' }, next: i + 1 }
  if (MD_LIST_RE.test(l)) return mdListBlock(lines, i)
  if (mdTableAt(lines, i)) return mdTableBlock(lines, i)
  return mdParagraphBlock(lines, i)
}

// Block tokens: heading | paragraph | code | quote | list | table | rule.
export function parseMarkdownBlocks(src: unknown): MarkdownBlock[] {
  const lines = String(src ?? '').replace(/\r\n?/g, '\n').split('\n')
  const blocks: MarkdownBlock[] = []
  let i = 0
  while (i < lines.length) {
    if (!lines[i]!.trim()) { i++; continue }
    const { block, next } = mdBlockAt(lines, i)
    blocks.push(block)
    i = next
  }
  return blocks
}

// GET /workstreams/{tenant}/report -> view model. Lines that still mention holdout are withheld client
// side too; the filename is always the bare `investigation.md`, never a path.
export function reportView(data: unknown): ReportView {
  const r = isPlainRecord(data) ? data : {}
  const content = r.content
  if (r.exists !== true || typeof content !== 'string') return { exists: false }
  let redacted = r.redacted === true
  const lines = content.split('\n').map(line => {
    if (!mentionsHoldout(line)) return line
    redacted = true
    return '[redacted]'
  })
  const size = typeof r.size_bytes === 'number' && Number.isFinite(r.size_bytes) && r.size_bytes >= 0 ? r.size_bytes : utf8Bytes(content)
  return {
    exists: true,
    content: lines.join('\n'),
    truncated: r.truncated === true,
    redacted,
    sizeBytes: size,
    shownBytes: utf8Bytes(lines.join('\n')),
    updated: typeof r.updated_at === 'string' ? fmtTrailClock(r.updated_at) : null
  }
}
