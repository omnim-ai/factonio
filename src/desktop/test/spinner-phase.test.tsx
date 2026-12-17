// The spinner phase lock (`components/Glyph.tsx`): spinners mounted in one render pass share one phase even when the
// clock advances between their mounts; a later pass samples again, so late mounts still join the shared rotation.
// No JSX: components load after ./harness mocks the jsx-runtime.
import { afterEach, describe, expect, spyOn, test } from 'bun:test'
import { Hooks, env, expand, findAll, byAttr } from './harness'

const { Glyph } = await import('../components/Glyph')

const spin = (key: string) => ({ type: Glyph, props: { kind: 'spin' }, key })
const delays = (tree: unknown) => findAll(tree, byAttr('data-glyph', 'spinner')).map(h => (h.node.props['style'] as { animationDelay: string }).animationDelay)

afterEach(() => { env.hooks = new Hooks() })

describe('spinner phase lock', () => {
  test('one render pass straddling a millisecond (and a period wrap) yields one phase; a later pass joins the rotation', async () => {
    let t = 1_198.6
    const now = spyOn(performance, 'now').mockImplementation(() => (t += 0.7))
    try {
      env.hooks = new Hooks()
      const first = expand([spin('a'), spin('b'), spin('c')], 'root')
      expect(delays(first)).toEqual(['-1199ms', '-1199ms', '-1199ms'])
      // A re-render keeps every mount phase even though the clock moved on.
      expect(delays(expand([spin('a'), spin('b'), spin('c')], 'root'))).toEqual(['-1199ms', '-1199ms', '-1199ms'])
      await Promise.resolve()
      t = 3_700
      // A late mount in a later pass samples the clock again: it lands on the same global rotation.
      expect(delays(expand([spin('a'), spin('b'), spin('c'), spin('d'), spin('e')], 'root')))
        .toEqual(['-1199ms', '-1199ms', '-1199ms', '-100ms', '-100ms'])
    } finally { now.mockRestore() }
  })
})
