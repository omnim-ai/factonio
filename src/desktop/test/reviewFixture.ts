import type { ActionV2 } from '../types/api.generated'

export function reviewItem(workstream: string, scope: 'checks' | 'specialists' = 'checks', state: 'open' | 'left' | 'accepted' = 'open') {
  const pending = state === 'open'
  const accepted = state === 'accepted'
  const { round, reason, findings, card_id, prefix } = {
    checks: { round: 'AI review · Round 2', reason: 'AI review rejected', card_id: 't_code', prefix: 'a',
      findings: 'Code Check · Rejected: Links expire early.\nBehavior Check · Inconclusive: No mail server.' },
    specialists: { round: 'Required specialist reviews · Round 1', reason: 'Specialist review rejected: SDK compatibility', card_id: 't_sdk', prefix: 'b',
      findings: 'SDK compatibility · Rejected: LegacyClient.fetch_all() is gone.' },
  }[scope]
  const title = `${round}: ${accepted ? 'Take back acceptance' : 'Accept'} for #42 at 4c1d9e27 into main?`
  const suffix = prefix + ({ open: '1', left: '2', accepted: '3' })[state]
  const offer = (option: string, label: string, effect: string, required: boolean): ActionV2 => ({
    kind: 'decide', label, consequence_label: effect, enabled: true, disabled_reason: null, endpoint: '/v2/decide', method: 'POST',
    pins: { stream: workstream, question: `e_${suffix.padStart(12, '0')}`, digest: suffix.repeat(32), option },
    inputs: [{ name: 'note', label: required ? 'Note' : 'Note (optional)', type: 'multiline', required, max_length: 4000, initial: null }],
    confirmation: 'confirm', accepts_idempotency_key: false, still_waits: accepted ? true : null,
  })
  const actions = [accepted ? offer('take_back', 'Take back acceptance', 'Block landing again.', true) :
    offer('accept_review', 'Accept review', 'Accept responsibility for this round only. This does not publish, land or waive any other check.', true)]
  if (pending) actions.push(offer('leave_review', 'Leave it', 'Keep the rejection in force. You can still accept it later.', false))
  const options = actions.map(a => ({ id: a.pins['option'], label: a.label, consequence: a.consequence_label, recommended: a.pins['option'] === 'leave_review' }))
  return { id: `decision-${suffix.padStart(16, '0')}`, kind: 'decision', workstream, unit_key: 'pr:42', repo: 'acme-api', card_id,
    title, context: reason, reason, created_ms: Date.now() - 300000, deep_link: '', in_session: null,
    needs_you: pending, lane: pending ? 'needs_you' : 'handled', lane_reason: state === 'left' ? 'Left by owner · 23 Dec 2026, 11:32 UTC.' : null,
    sentence: title, actions,
    intervention: { type: 'decision', headline: title, why: `acme-api · Change #42 · 4c1d9e27 into main\n${findings}\nThe original verdict stays on the record.`, options, goal: null, answer: null, responses: [], recommendation: null } }
}

// A quiet Inbox follow-up is still an open question when read by id.
export function openReview(items: unknown[], question: unknown) {
  const item = (items as ReturnType<typeof reviewItem>[]).find(i => i.actions?.[0]?.pins?.['question'] === question)
  return item && { ...item, needs_you: true, lane: 'needs_you' }
}
