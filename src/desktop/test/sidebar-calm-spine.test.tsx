// Rendered sidebar Signal Spine: stage details open inline beneath their stage, running
// stages wear a 3x3 Raster Scan spine node, the Mechanical Verification stage is a local 2-check-group grid with a structured
// breakdown (the blocking check group holds, validated head SHA), the live Merge Gate card carries CI, and popover
// card rows keep a chevron.
import { describe, expect, test } from 'bun:test'
import type { HostNode } from './harness'
import { STYLES } from '../styles/styles'

function propStrings(props: Record<string, unknown>, out: string[]): string[] {
  for (const [k, v] of Object.entries(props)) {
    if (k === 'children') strings(v, out)
    else if (typeof v === 'string' || typeof v === 'number') out.push(String(v))
  }
  return out
}

/** Every string a DOM serializer would emit: text nodes and string/number attributes. */
function strings(node: unknown, out: string[] = []): string[] {
  if (Array.isArray(node)) {
    for (const n of node) strings(n, out)
  } else if (typeof node === 'object' && node !== null) {
    propStrings((node as HostNode).props, out)
  } else if (node !== null && node !== undefined && typeof node !== 'boolean') {
    out.push(String(node))
  }
  return out
}

describe('collapsed Two-Line Signal Header', () => {

  test('collapsed Row 2 reserves the progress width; only the breakdown and phase note shrink and ellipsize', () => {
    const rule = (sel: string) => {
      const open = `\n${sel} {`
      const start = STYLES.indexOf(open)
      const end = start < 0 ? -1 : STYLES.indexOf('}', start + open.length)
      return end < 0 ? '' : STYLES.slice(start + open.length, end)
    }
    expect(rule('.fc-sb-ws-prog')).toContain('flex: none;')
    expect(rule('.fc-sb-ws-r2-right')).toContain('flex: 0 1 auto; min-width: 0; overflow: hidden;')
    expect(rule('.fc-sb-ws-breakdown')).toContain('flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis;')
    expect(rule('.fc-sb-ws-breakdown')).toContain('white-space: nowrap;')
    expect(rule('.fc-sb-ws-phase-note')).toContain('flex: 1 1 auto; min-width: 0;')
    expect(rule('.fc-sb-mode')).toContain('flex: none;')
  })
})


describe('collapsed Done completion duration', () => {

  test('calm tabular styling that never hides or shrinks at narrow pane widths', () => {
    const css = STYLES.replace(/\/\*[\s\S]*?\*\//g, '')
    const rule = (sel: string) => {
      const open = `\n${sel} {`
      const start = css.indexOf(open)
      const end = start < 0 ? -1 : css.indexOf('}', start + open.length)
      return end < 0 ? '' : css.slice(start + open.length, end)
    }
    expect(rule('.fc-sb-ws-dur')).toBe(' flex: none; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10.5px; color: var(--ui-text-secondary); white-space: nowrap; ')
    expect(rule('.fc-sb-ws-r2-right:has(> .fc-sb-ws-dur)')).toBe(' flex-shrink: 0; ')
    // No container / media rule ever hides, clips or shrinks it.
    expect(css.match(/[^{}]*fc-sb-ws-dur[^{]*\{[^}]*\}/g)?.map(r => r.trim())).toEqual([`.fc-sb-ws-r2-right:has(> .fc-sb-ws-dur) {${rule('.fc-sb-ws-r2-right:has(> .fc-sb-ws-dur)')}}`, `.fc-sb-ws-dur {${rule('.fc-sb-ws-dur')}}`])
  })
})

// --- Option A Inline Ledger (framing) and footer-less card rows ----------------------------------

describe('framing Inline Ledger', () => {

  test('the retired framing fold leaves no styles behind', () => {
    expect(['.fc-sb-frame-fold', '.fc-sb-frame-steps', '.fc-sb-frame-body'].filter(s => STYLES.includes(s))).toEqual([])
  })

  test('the ledger status pill has its own class, leaving the scope-filter .fc-sb-pill rule unique', () => {
    expect([STYLES.match(/\.fc-sb-pill \{/g)?.length, STYLES.includes('.fc-sb-lpill[data-tone="bad"]')]).toEqual([1, true])
  })

  test('framing styles: narrow-rail model hiding and no outer frame running cue', () => {
    expect(STYLES).toMatch(/@container fc-sb \(max-width: 275px\) \{\s*\.fc-sb-lg-model \{ display: none; \}/)
    expect(STYLES).not.toContain('.fc-sb-frame[data-running')
    expect(STYLES).toContain('.fc-sb-lg-item[data-role="judge"] { border-top: 1px dashed')
  })
})

describe('Raster Scan running cue styles', () => {
  const css = STYLES.replace(/\/\*[\s\S]*?\*\//g, '')

  test('a host-token 9.2px 3x3 grid whose dots step down to a quiet floor over 1.62s', () => {
    expect(css).toContain('--fc-mtx-dim: 0.24;')
    expect(css).toContain('.fc-mtx { display: inline-grid; grid-template-columns: repeat(3, 2.2px); grid-template-rows: repeat(3, 2.2px); gap: 1.3px; width: 9.2px; height: 9.2px; flex: none; color: var(--fc-tone, var(--fc-sb-run)); }')
    expect(css).toContain('.fc-mtx > i { display: block; width: 2.2px; height: 2.2px; border-radius: 0.65px; background: currentColor; animation: fc-mtx-scan 1.62s ease-out infinite; }')
    expect(css).toContain('@keyframes fc-mtx-scan { 0% { opacity: 1; } 24% { opacity: 0.5; } 46%, 100% { opacity: var(--fc-mtx-dim, 0.24); } }')
  })

  test('the dots light in serpentine order 1 2 3 6 5 4 7 8 9, 0.14s apart', () => {
    const delays = [...css.matchAll(/\.fc-mtx > i:nth-child\((\d)\) \{ animation-delay: ([\d.]+)s; \}/g)].map(m => [Number(m[1]), Number(m[2])])
    const order = [...delays].sort((a, b) => (a[1] ?? 0) - (b[1] ?? 0)).map(d => d[0])
    expect(order).toEqual([1, 2, 3, 6, 5, 4, 7, 8, 9])
    expect(delays.map(d => Math.round((d[1] ?? 0) * 100)).sort((a, b) => a - b)).toEqual([0, 14, 28, 42, 56, 70, 84, 98, 112])
  })

  test('reduced motion holds all nine dots steady; no sweep or breathing cue survives', () => {
    expect(css).toMatch(/@media \(prefers-reduced-motion: reduce\) \{[^@]*\.fc-sb \.fc-mtx > i \{ animation: none; opacity: 0\.85; \}/)
    expect(STYLES.match(/fc-vf-sweep|fc-sb-ws-sweep|fc-sb-sweep|fc-sb-breath/g)).toBeNull()
    expect(css).toContain('.fc-sb-dot[data-status="running"][data-calm="true"] { animation: none; border: 0; background: var(--fc-sb-run); box-shadow: none; }')
    // Non-phase controls keep their own motion.
    for (const kf of ['@keyframes fc-sb-rot', '@keyframes fc-sb-slide', '@keyframes fc-sb-pulse', '@keyframes fc-spin']) expect(css).toContain(kf)
  })
})
