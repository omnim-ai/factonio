// Overview time-range quick filters: the rendered `.fc-ranges` segmented control on `/factonio`,
// its `aria-pressed` state, the range heading and the `/metrics` + `/metrics/history` requests.
import { describe, expect, test } from 'bun:test'
import { byAttr, env, findAll, fire, find, get, hasCls, mountPage, normText } from './harness'

const rangeButtons = (tree: unknown) =>
  findAll(get(tree, hasCls('fc-ranges'), 'range selector'), n => n.type === 'button')
    .map(h => [h.node.props['data-range'], h.node.props['aria-pressed']])
const heading = (tree: unknown) => normText(get(tree, byAttr('id', 'fc-range-h'), 'range heading'))

// Run the recorded `metrics` / `metrics-history` query functions and return the REST paths they hit.
async function fetchedPaths(rests: { path: string }[]): Promise<string[]> {
  const before = rests.length
  for (const q of env.queries) {
    if (q.key[1] === 'metrics' || q.key[1] === 'metrics-history') await q.fn?.({} as never)
  }
  return rests.slice(before).map(r => r.path)
}

describe('Overview range quick filters', () => {
  test('renders 1d, 3d, 7d, 30d, 90d, all with 30d pressed by default', async () => {
    const m = mountPage('overview')
    const tree = m.render()
    expect(rangeButtons(tree)).toEqual([['1d', 'false'], ['3d', 'false'], ['7d', 'false'], ['30d', 'true'], ['90d', 'false'], ['all', 'false']])
    expect(heading(tree)).toBe('Last 30 days')
    expect(await fetchedPaths(m.rests)).toEqual(['/metrics?range=30d', '/metrics/history?since=30d&limit=100'])
  })

  const cases = [['1d', 'Last 24 hours'], ['3d', 'Last 3 days'], ['7d', 'Last 7 days'], ['90d', 'Last 90 days'], ['all', 'All time']] as const
  for (const [r, label] of cases) {
    test(`clicking ${r} presses it, relabels the heading and refetches with ${r}`, async () => {
      const m = mountPage('overview')
      fire(find(m.render(), n => n.type === 'button' && n.props['data-range'] === r))
      const tree = m.render()
      expect(rangeButtons(tree).filter(([, p]) => p === 'true')).toEqual([[r, 'true']])
      expect(heading(tree)).toBe(label)
      expect(await fetchedPaths(m.rests)).toEqual([`/metrics?range=${r}`, `/metrics/history?since=${r}&limit=100`])
    })
  }
})
