import { describe, expect, test } from 'bun:test'
import * as C from './constants'

describe('routes, ids and numeric limits', () => {
  test('scalar constants are pinned', () => {
    expect([C.ROUTE_PATH, C.PANE_ID, C.LIVE_TICK_MS, C.SHA_SHORT]).toEqual(['/factonio', 'factonio:pane', 1000, 12])
  })
})
