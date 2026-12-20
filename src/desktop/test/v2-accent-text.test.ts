// Small accent-coloured text paints the shared theme-aware --fc2-accent-text / --fc2-info-text, never the raw host
// accent or info tone (those stay for borders, fills and focus rings). The Chromium sweep in
// tests/test_desktop_accent_chromium.py measures the rendered ratios; this guards new rules before they render.
import { describe, expect, test } from 'bun:test'

const { STYLES } = await import('../styles/styles')

const rawAccentText = (css: string): string[] =>
  [...css.matchAll(/(?<![\w-])color:([^;}]*)/g)].map(m => m[0].trim()).filter(d => /var\(--(?:ui-accent|ui-info|fc2-info|fc2-focus)\b(?!-)/.test(d))

describe('accent text colour', () => {
  test('no text colour paints the raw host accent or info tone', () => {
    expect(rawAccentText(STYLES)).toEqual([])
  })

  test('a new raw-accent link fails the guard; shared text values and non-text accents pass', () => {
    const added = `${STYLES}\n.fc2-new-link { color: var(--ui-accent); }\n.fc2-new-note { color: color-mix(in srgb, var(--fc2-info) 70%, var(--fc2-fg-0)); }`
    expect(rawAccentText(added)).toEqual(['color: var(--ui-accent)', 'color: color-mix(in srgb, var(--fc2-info) 70%, var(--fc2-fg-0))'])
    const fine = '.a { color: var(--fc2-accent-text); border-color: var(--fc2-info); text-decoration-color: var(--ui-accent); outline: 2px solid var(--fc2-focus); }'
    expect(rawAccentText(fine)).toEqual([])
  })

  test('light mixes the accent toward the text colour; dark keeps the raw accent; host info still wins', () => {
    expect(STYLES).toContain('--fc2-accent-text: light-dark(color-mix(in srgb, var(--ui-accent, var(--fc2-fg-0)) 60%, var(--fc2-fg-0)), var(--ui-accent, var(--fc2-fg-0)));')
    expect(STYLES).toContain('--fc2-info-text: var(--ui-info, var(--fc2-accent-text));')
    expect(STYLES).toContain('.fc2-dep-change > .fc2-link { min-width: 24px; }')
  })
})
