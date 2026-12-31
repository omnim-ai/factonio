import { describe, expect, test } from 'bun:test'
import './harness'

const { failureOf, receiptOf } = await import('../api/actions')

const ID = 'e_a41bc51e80d2'

describe('a plan receipt', () => {
  test('an unknown write claims neither a recording nor its absence', () => {
    expect(failureOf({ kind: 'decide' }, new Error()).message).toBe('Could not confirm your answer. Check the question before trying again.')
  })

  test('names the saved decision once, whether it is new, and only a proven delivery', () => {
    for (const message of [
      'Approval recorded.', 'Hold already recorded. Nothing new was written.', 'Hold recorded.',
      'Request recorded. Delivery to Define is pending.',
      'Request recorded. Define Card t_1 delivers your request.',
      'Request already recorded. No new decision was written. Define Card t_1 delivers your request.',
    ]) expect(receiptOf('decide', { decision_id: ID, message })).toBe(`${message} (${ID})`)
  })

  test('does not invent a decision ID or a delivery for an answer without one', () => {
    for (const answer of [null, undefined, 'x', {}, { decision_id: null }, { decision_id: ' ' }, { decision_id: 7 }]) expect(receiptOf('decide', answer)).toBe('Recorded')
    for (const kind of ['decline', 'grant']) expect(receiptOf(kind, { decision_id: ID })).toBe('Recorded')
    for (const delivery of [null, 'pending', 'refused', 'done']) {
      expect(receiptOf('decide', { decision_id: ID, delivery })).toBe(`Answer recorded. (${ID})`)
    }
  })
})
