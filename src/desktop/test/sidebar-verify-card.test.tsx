// Rendered unified AI Verification card: Code | Behavior live inside one `.fc-vf-stage.fc-vf-verify` that
// mirrors the Mechanical Verification card (header + combined pill over a 2-column grid of clickable cells),
// and the spine rail / dots / running Raster Scan nodes share one CSS geometry so every centre sits on the rail.
import { describe, expect, test } from 'bun:test'
import { STYLES } from '../styles/styles'

// --- styles ------------------------------------------------------------------------------------------

const CSS = STYLES.replace(/\/\*[\s\S]*?\*\//g, '')

function rule(selector: string): string {
  const bodies: string[] = []
  for (const [, sels = '', body = ''] of CSS.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (sels.split(',').some(s => s.trim() === selector)) bodies.push(body)
  }
  if (bodies.length === 0) throw new Error(`missing rule ${selector}`)
  return bodies.join(' ')
}

/** Every `@container fc-sb (max-width: Npx)` block, in stylesheet order, with its offset. */
function containers(px: number): { at: number; body: string }[] {
  const head = `@container fc-sb (max-width: ${px}px) {`
  const blocks: { at: number; body: string }[] = []
  for (let at = CSS.indexOf(head); at >= 0; at = CSS.indexOf(head, at + 1)) blocks.push({ at, body: CSS.slice(at, CSS.indexOf('\n}', at)) })
  if (blocks.length === 0) throw new Error(`missing container ${px}px`)
  return blocks
}

/** The joined bodies of the `@container fc-sb (max-width: Npx)` blocks. */
function container(px: number): string {
  return containers(px).map(b => b.body).join('\n')
}

describe('spine geometry and Verify styles', () => {
  test('the rail and every dot share one geometry centred on the rail', () => {
    const vf = rule('.fc-vf')
    for (const decl of ['--vf-pad: 16px', '--vf-stage-bw: 1px', '--vf-rail-x: 5.5px', '--vf-rail-w: 1px', '--vf-dot: 7px', '--vf-head-h: 28px', 'padding-left: var(--vf-pad)']) expect(vf).toContain(decl)
    expect(rule('.fc-vf::before')).toContain('left: calc(var(--vf-rail-x) - var(--vf-rail-w) / 2)')
    expect(rule('.fc-vf::before')).toContain('width: var(--vf-rail-w)')
    const dot = rule('.fc-vf-stage::before')
    expect(dot).toContain('left: calc(var(--vf-rail-x) - var(--vf-pad) - var(--vf-stage-bw) - var(--vf-dot) / 2)')
    expect(dot).toContain('width: var(--vf-dot)')
    expect(rule('.fc-vf-stage')).toContain('border: var(--vf-stage-bw) solid')
    // Both two-section cards centre their dot on the header row.
    expect(rule('.fc-vf-verify::before')).toContain('top: calc(var(--vf-head-h) / 2)')
    expect(rule('.fc-vf-checks::before')).toContain('top: calc(var(--vf-head-h) / 2)')
    // Numeric check: dot centre minus rail centre is zero for the declared variables.
    const [pad, bw, railX, railW, dotW] = [16, 1, 5.5, 1, 7]
    const railCenter = railX - railW / 2 + railW / 2
    const dotCenter = pad + bw + (railX - pad - bw - dotW / 2) + dotW / 2
    expect(Math.abs(dotCenter - railCenter)).toBeLessThanOrEqual(0.5)
  })

  test('a running stage swaps its dot for a Raster Scan node centred on the rail over an opaque knockout', () => {
    expect(rule('.fc-vf')).toContain('--vf-node: 13px')
    const node = rule('.fc-vf-node')
    for (const decl of ['position: absolute', 'left: calc(var(--vf-rail-x) - var(--vf-pad) - var(--vf-stage-bw) - var(--vf-node) / 2)', 'top: 13px', 'width: var(--vf-node)', 'height: var(--vf-node)', 'background: var(--ui-bg-elevated, var(--ui-bg-sidebar))', 'place-items: center', 'transform: translateY(-50%)', 'pointer-events: none', 'z-index: 2']) expect(node).toContain(decl)
    expect(rule('.fc-vf-verify > .fc-vf-node')).toContain('top: calc(var(--vf-head-h) / 2)')
    expect(rule('.fc-vf-checks > .fc-vf-node')).toContain('top: calc(var(--vf-head-h) / 2)')
    expect(rule('.fc-vf-stage[data-running="true"]::before')).toContain('display: none')
    // Numeric check: the node centre (border-box aware: the stage's padding edge sits past its border) is on the rail.
    const [pad, bw, railX, railW, nodeW] = [16, 1, 5.5, 1, 13]
    const railCenter = railX - railW / 2 + railW / 2
    const nodeCenter = pad + bw + (railX - pad - bw - nodeW / 2) + nodeW / 2
    expect(Math.abs(nodeCenter - railCenter)).toBeLessThanOrEqual(0.5)
    // The 9.2px grid sits inside the 13px knockout so the rail breaks cleanly above and below it.
    expect(rule('.fc-mtx')).toContain('width: 9.2px; height: 9.2px')
  })

  test('a running stage wears a calm static border tint, never a background fill, before hover and selection', () => {
    const tint = rule('.fc-vf-stage[data-running="true"]')
    expect(tint).toContain('border-color: color-mix(in srgb, var(--fc-tone, var(--fc-sb-run)) 36%, var(--ui-stroke-secondary))')
    expect(tint).not.toMatch(/background|animation/)
    const at = CSS.indexOf('.fc-vf-stage[data-running="true"] { border-color')
    expect(at).toBeGreaterThanOrEqual(0)
    expect(CSS.indexOf('.fc-vf-stage:hover {')).toBeGreaterThan(at)
    expect(CSS.indexOf('.fc-vf-stage:has(> .fc-vf-btn[aria-pressed="true"])')).toBeGreaterThan(at)
  })

  test('an Outdated CI cell and row read amber warning, never neutral gray', () => {
    for (const sel of ['.fc-vf-ck[data-state="outdated"] > .v', '.fc-vf-ck[data-state="outdated"] .fc-sb-i', '.fc-vf-ck-row[data-state="outdated"] .fc-sb-i', '.fc-vf-ck-row[data-state="outdated"] .fc-vf-ck-row-val']) {
      expect(rule(sel)).toContain('color: var(--fc-sb-warn-text)')
      expect(rule(sel)).not.toContain('--ui-text-tertiary')
    }
    expect(rule('.fc-vf-ck[data-state="outdated"]')).toContain('var(--fc-sb-warn)')
  })

  test('the AI Verification card mirrors the Mechanical Verification card with uniform 1px borders', () => {
    for (const decl of ['flex-direction: column', 'padding: 0', 'gap: 0']) expect(rule('.fc-vf-verify')).toContain(decl)
    expect(rule('.fc-vf-head')).toContain('min-height: var(--vf-head-h)')
    const grid = rule('.fc-vf-vf-grid')
    for (const decl of ['grid-template-columns: repeat(2, minmax(0, 1fr))', 'border-top: 1px solid var(--ui-stroke-tertiary)']) expect(grid).toContain(decl)
    expect(rule('.fc-vf-cell + .fc-vf-cell')).toContain('border-left: 1px solid var(--ui-stroke-tertiary)')
    expect(rule('.fc-vf-cell')).toContain('border: 0')
    expect(rule('.fc-vf-cell-m')).toContain('tabular-nums')
    expect(rule('.fc-vf-stage[data-tone="wait"]:not(.fc-vf-checks):not(.fc-vf-verify)')).toContain('border-style: dashed')
    expect(rule('.fc-vf[data-held="fail"] .fc-vf-verify::before')).toContain('var(--dt-destructive)')
    expect(rule('.fc-vf[data-held="pending"] .fc-vf-verify::before')).toContain('var(--fc-sb-warn)')
    expect(rule('.fc-sb-detail[data-stage="code"]::after')).toContain('left: calc(25% - 4px)')
    expect(rule('.fc-sb-detail[data-stage="behavior"]::after')).toContain('left: calc(75% - 4px)')
    expect(STYLES).not.toMatch(/fc-vf-(?:split|tile|dot)\b/)
  })

  test('narrow panes stack the AI Verification grid; both stage headers always wrap', () => {
    const narrow = container(265)
    expect(narrow).toContain('.fc-vf-vf-grid { grid-template-columns: minmax(0, 1fr); }')
    expect(narrow).toContain('.fc-vf-cell + .fc-vf-cell { border-left: 0; border-top: 1px solid var(--ui-stroke-tertiary); }')
    expect(narrow).toContain('.fc-sb-detail[data-stage="code"]::after, .fc-sb-detail[data-stage="behavior"]::after { left: 20px; }')
    // The longer Mechanical / AI Verification labels wrap their timer and pill at every width, not only <= 300px.
    for (const head of ['.fc-vf-checks > .fc-vf-btn', '.fc-vf-head']) for (const decl of ['flex-wrap: wrap', 'row-gap: 3px']) expect(rule(head)).toContain(decl)
    expect(container(300)).toContain('.fc-vf-checks .fc-vf-meta { font-size: 10px; }')
    expect(container(300)).not.toContain('flex-wrap')
  })

  test('the narrow left-aligned caret override follows the equally specific desktop caret rules', () => {
    const narrowCaret = '.fc-sb-detail[data-stage="code"]::after, .fc-sb-detail[data-stage="behavior"]::after { left: 20px; }'
    const overrides = containers(265).filter(b => b.body.includes(narrowCaret))
    expect(overrides).toHaveLength(1)
    const desktop = [
      '.fc-sb-detail[data-stage="code"]::after { left: calc(25% - 4px); }',
      '.fc-sb-detail[data-stage="behavior"]::after { left: calc(75% - 4px); }',
    ].map(decl => {
      const at = CSS.indexOf(decl)
      expect(at).toBeGreaterThanOrEqual(0)
      expect(CSS.indexOf(decl, at + 1)).toBe(-1)
      return at
    })
    // Same specificity, so source order decides: the container override must come last to win.
    for (const at of desktop) expect(overrides[0]?.at ?? -1).toBeGreaterThan(at)
  })

  test('lab rows stack vertically at every width; the narrow override follows the base rule', () => {
    const lanes = rule('.fc-vf-cell-m[data-lanes="true"]')
    for (const decl of ['flex-direction: column', 'flex-wrap: nowrap', 'align-items: stretch', 'width: 100%']) expect(lanes).toContain(decl)
    for (const decl of ['display: flex', 'min-width: 0', 'white-space: nowrap']) expect(rule('.fc-vf-mark')).toContain(decl)
    expect(rule('.fc-vf-mark-v')).toContain('text-overflow: ellipsis')
    expect(rule('.fc-vf-mark > .fc-vf-cell-dur')).toContain('margin-left: auto')
    const narrow = '.fc-vf-cell-m[data-lanes="true"] { flex: 1 0 100%; justify-content: flex-start; }'
    const block = containers(265).find(b => b.body.includes(narrow))
    expect(block?.at ?? -1).toBeGreaterThan(CSS.indexOf('.fc-vf-cell-m[data-lanes="true"] { padding-left: 0'))
  })

  test('Countersigned reads settled: a solid spine dot, a warm-neutral pill, cell, lane mark and detail accent', () => {
    expect(rule('.fc-vf-stage[data-tone="muted"]::before')).toContain('background: var(--fc-sb-settled)')
    expect(rule('.fc-vf-ck-pill[data-tone="muted"]')).toContain('color: var(--fc-sb-settled-text)')
    expect(rule('.fc-vf-ck-pill[data-tone="muted"]')).toContain('background: color-mix(in srgb, var(--fc-sb-settled) 12%, transparent)')
    expect(rule('.fc-vf-cell[data-tone="muted"]')).toContain('background: color-mix(in srgb, var(--fc-sb-settled) 9%, transparent)')
    for (const sel of ['.fc-vf-cell[data-tone="muted"] .fc-sb-i', '.fc-vf-cell[data-tone="muted"] .v', '.fc-vf-mark[data-tone="muted"] b']) expect(rule(sel)).toContain('color: var(--fc-sb-settled-text)')
    expect(rule('.fc-sb-detail[data-tone="muted"]::before')).toContain('background: var(--fc-sb-settled)')
  })

  test('host tokens only: no literal colors anywhere in the stylesheet', () => {
    expect(STYLES.match(/#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?)\(/g)).toBeNull()
  })
})

describe('Countersigned check drawer', () => {

  test('countersign rows wrap at every width with host tokens only', () => {
    for (const sel of ['.fc-sb-cs-head', '.fc-sb-cs-facts', '.fc-sb-cs-meta', '.fc-sb-confirm-a', '.fc-sb-detail-f']) {
      for (const decl of ['flex-wrap: wrap', 'min-width: 0', 'overflow-wrap: anywhere']) expect(rule(sel)).toContain(decl)
    }
    expect(rule('.fc-sb-callout[data-tone="muted"]')).toContain('background: color-mix(in srgb, var(--fc-sb-settled) 9%, transparent)')
    expect(rule('.fc-sb-detail .fc-sb-callout[data-tone="muted"]')).toContain('border-left-color: var(--fc-sb-settled)')
    expect(rule('.fc-sb-cs-title')).toContain('color: var(--fc-sb-settled-text)')
  })
})
