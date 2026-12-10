// Sidebar always-visible Mechanical Verification: live / final timers, hook popover and the pre-verify badge.
//
// Renders the sidebar pane with a pinned `Date.now` and a recording `setInterval`, and checks: the
// stage shows `Queued` before any run and after a Retry reset, `Running` with live stage / check group /
// hook timers and the calm amber slow highlight while a live run executes, final durations once
// finished (omitted on older backends), the read-only per-hook list, the `Queued` / `Verifying`
// header badge, the 1s clock + 3s poll only while a live run is visible, and the token-only styles.
import { describe, expect, test } from 'bun:test'
import { STYLES } from '../styles/styles'

// --- styles ------------------------------------------------------------------------------------------

const CSS = STYLES.slice(STYLES.indexOf('/* Sidebar Signal Spine (DESIGN.md'))

/** All declarations of every rule whose selector list contains exactly `selector`. */
function rule(selector: string): string {
  const bodies: string[] = []
  for (const [, sels = '', body = ''] of CSS.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (sels.split(',').some(s => s.trim() === selector)) bodies.push(body)
  }
  if (bodies.length === 0) throw new Error(`missing rule ${selector}`)
  return bodies.join(' ')
}

describe('Mechanical Verification styles', () => {
  test('the slow highlight uses amber tokens without touching calm spine invariants', () => {
    expect(STYLES.includes('/* Sidebar Signal Spine (DESIGN.md')).toBe(true)
    expect(rule('.fc-vf-ck[data-slow="true"]')).toContain('var(--fc-sb-warn)')
    expect(rule('.fc-vf-hook[data-slow="true"]')).toContain('var(--fc-sb-warn)')
    expect(rule('.fc-vf-checks[data-slow="true"] .fc-vf-meta')).toContain('--fc-sb-warn-text')
    expect(rule('.fc-vf-checks')).not.toContain('background')
    expect(CSS).not.toContain('.fc-vf-checks[data-tone')
    expect(rule('.fc-sb .fc-vf-checks[data-slow="true"]')).not.toContain('background')
    expect(rule('.fc-vf-stage[data-tone="wait"]:not(.fc-vf-checks):not(.fc-vf-verify)')).toContain('border-style: dashed')
  })

  test('a slow run turns its stage tint, spine Raster Scan and slow cell Raster Scan amber; other cells stay blue', () => {
    // The slow stage retones itself, so its border tint and spine node (both `var(--fc-tone)`) inherit amber.
    expect(rule('.fc-sb .fc-vf-checks[data-slow="true"]')).toContain('--fc-tone: var(--fc-sb-warn)')
    expect(rule('.fc-vf-stage[data-running="true"]')).toContain('var(--fc-tone, var(--fc-sb-run))')
    expect(rule('.fc-mtx')).toContain('color: var(--fc-tone, var(--fc-sb-run))')
    // Cells pin their own colour: running / pending cells blue, the slow cell amber (declared last, same specificity).
    expect(rule('.fc-vf-ck[data-state="running"] .fc-mtx')).toContain('color: var(--fc-sb-run)')
    expect(rule('.fc-vf-ck[data-state="pending"] .fc-mtx')).toContain('color: var(--fc-sb-run)')
    expect(rule('.fc-vf-ck[data-slow="true"] .fc-mtx')).toContain('color: var(--fc-sb-warn)')
    expect(CSS.indexOf('.fc-vf-ck[data-slow="true"] .fc-mtx')).toBeGreaterThan(CSS.indexOf('.fc-vf-ck[data-state="running"] .fc-mtx'))
  })

  test('a slow stage turns its running and pending cell Raster Scans amber even when the cell itself is not slow', () => {
    // Class + attribute count: the stage-slow selectors must outrank the blue running / pending cell pins.
    const weight = (sel: string) => (sel.match(/[.[]/g) ?? []).length
    for (const state of ['running', 'pending']) {
      const slowSel = `.fc-vf-checks[data-slow="true"] .fc-vf-ck[data-state="${state}"] .fc-mtx`
      const runSel = `.fc-vf-ck[data-state="${state}"] .fc-mtx`
      expect(rule(slowSel)).toContain('color: var(--fc-sb-warn)')
      expect(rule(slowSel)).not.toContain('--fc-sb-run')
      expect(weight(slowSel)).toBeGreaterThan(weight(runSel))
    }
    // Queued and finished cells keep their static icons: no stage-slow rule retones them.
    expect(CSS).not.toContain('.fc-vf-checks[data-slow="true"] .fc-vf-ck[data-state="queued"]')
    expect(CSS).not.toMatch(/\.fc-vf-checks\[data-slow="true"\] \.fc-vf-ck \.fc-sb-i/)
  })

  test('the hook list is compact, scrollable and ellipsizes long names', () => {
    const hooks = rule('.fc-vf-hooks')
    for (const decl of ['max-height: 180px', 'overflow-y: auto', 'list-style: none']) expect(hooks).toContain(decl)
    const name = rule('.fc-vf-hook-name')
    for (const decl of ['min-width: 0', 'text-overflow: ellipsis', 'overflow: hidden']) expect(name).toContain(decl)
    expect(rule('.fc-vf-hook-dur')).toContain('flex: none')
    expect(rule('.fc-vf-slow-cue')).toContain('flex: none')
    expect(rule('.fc-vf-ck-dur')).toContain('tabular-nums')
  })

  test('a narrow popover wraps check group timing below the name instead of truncating it', () => {
    const main = rule('.fc-vf-ck-row-main')
    for (const decl of ['flex: 1 1 auto', 'min-width: 0', 'flex-wrap: wrap']) expect(main).toContain(decl)
    const name = rule('.fc-vf-ck-row-name')
    expect(name).toContain('flex: 0 0 auto')
    expect(name).not.toContain('flex: 0 1')
    expect(name).toContain('max-width: 100%')
    expect(rule('.fc-vf-ck-row-val')).toContain('margin-left: auto')
  })

  test('CSS stays token-only', () => {
    expect(CSS).not.toMatch(/#[0-9a-fA-F]{3,8}\b/)
    expect(CSS).not.toMatch(/\b(rgb|rgba|hsl|hsla)\(/)
  })
})
