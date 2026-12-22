// Load components after the harness installs its JSX runtime.
import { describe, expect, test } from 'bun:test'
import { expand, findAll, get } from './harness'

const { Glyph } = await import('../components/Glyph')
const { StateGlyph } = await import('../components/Spine')

describe('running indicator', () => {
  test('simultaneous and late mounts show the same static shape, named unless decorative', async () => {
    const render = (labels: (string | null | undefined)[]) => findAll(expand(labels.map((label, key) =>
      ({ type: Glyph, props: { kind: 'running', label }, key: String(key) }))), n => n.type === 'svg').map(h => h.node)
    const first = render([undefined, null])
    await Promise.resolve()
    const marks = render([undefined, null, 'Drafting'])
    expect(marks.slice(0, 2)).toEqual(first)
    expect(marks.map(({ props: p }) => [p['role'], p['aria-label'], p['aria-hidden']])).toEqual([
      ['img', 'Running', undefined], [undefined, undefined, 'true'], ['img', 'Drafting', undefined],
    ])
    for (const { props: p } of marks) {
      expect([p['data-glyph'], p['viewBox'], p['focusable']]).toEqual(['running', '0 0 11 11', 'false'])
      expect([p['style'], p['ref'], p['onAnimationStart']]).toEqual([undefined, undefined, undefined])
      expect(get(p['children'], n => n.type === 'path').props['d']).toMatch(/^M[^M]+M[^M]+$/)
    }
  })

  test('the same stage changes shape as it starts, settles and runs again', () => {
    const mark = (state: string) => get(expand({ type: StateGlyph, props: { state }, key: 'stage' }), n => n.type === 'svg').props['data-glyph']
    expect(['pending', 'running', 'pass', 'running', 'fail'].map(mark)).toEqual(['ring', 'running', 'check', 'running', 'x'])
  })
})
