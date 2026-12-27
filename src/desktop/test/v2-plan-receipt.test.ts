import { describe, expect, test } from 'bun:test'
import { PLAN_UNCONFIRMED, planReceipt } from '../api/planReceipt'

const ID = 'd_a41bc51e80d2'

describe('a plan receipt', () => {
  test('names the saved decision once, whether it is new, and only a proven delivery', () => {
    for (const [choice, over, said] of [
      ['approve', { replayed: false }, `Approval recorded (decision ${ID})`],
      ['hold', { replayed: true }, `Hold already recorded (decision ${ID}). Nothing new was written`],
      ['hold', { replayed: 'yes' }, `Hold recorded (decision ${ID})`],
      ['approve', { delivery: 'pending' }, `Approval recorded (decision ${ID})`],
      ['request-changes', { delivery: 'pending', revision_card_id: null }, `Request recorded (decision ${ID}). Delivery to Define is pending`],
      ['request-changes', { delivery: 'pending', revision_card_id: 't_1' }, `Request recorded (decision ${ID}). Delivery to Define is pending`],
      ['request-changes', { delivery: 'delivered', revision_card_id: 't_1' }, `Request recorded (decision ${ID}). Define Card t_1 delivers your request`],
      ['request-changes', { delivery: 'delivered', revision_card_id: 't_1', replayed: true }, `Request already recorded (decision ${ID}). No new decision was written. Define Card t_1 delivers your request`],
      ['request-changes', { delivery: 'delivered', revision_card_id: ' ' }, `Request recorded (decision ${ID})`],
      ['request-changes', { revision_card_id: 't_1' }, `Request recorded (decision ${ID})`],
    ] as const) expect(planReceipt(choice, { decision_id: ID, ...over })).toBe(said)
  })

  test('is none for an answer without a decision ID or a choice it does not know', () => {
    for (const answer of [null, undefined, 'x', {}, { decision_id: null }, { decision_id: ' ' }, { decision_id: 7 }]) expect(planReceipt('approve', answer)).toBeNull()
    for (const choice of ['grant', undefined, null]) expect(planReceipt(choice, { decision_id: ID })).toBeNull()
  })

  test('an unknown write claims neither a recording nor its absence', () => {
    expect(PLAN_UNCONFIRMED).toBe('We couldn\u2019t confirm whether your choice was recorded. Check Plan status before trying again.')
  })
})
