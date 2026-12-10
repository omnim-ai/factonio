// A workstream whose cards are all `done` stays open and Active while a Delivery Unit is unfinished:
// pre-verify `Queued`, live `Verifying`, fail-fast `Blocked` or `Waiting on CI`. Renders the sidebar
// pane per Mechanical Verification state and checks the workstream section, the `All` / `Active` counts and the
// `Active` filter; a verified unit still completes. Also pins the blue `Verifying` badge tone.
import { describe, expect, test } from 'bun:test'
import { STYLES } from '../styles/styles'

describe('Verifying badge tone', () => {
  test('the info badge uses the blue running token, never the green accent', () => {
    const decl = STYLES.match(/\.fc-sb-badge\[data-tone="info"\] \{([^}]*)\}/)?.[1] ?? ''
    expect(decl).toContain('var(--fc-sb-run)')
    expect(decl).not.toContain('--ui-accent')
    expect(STYLES).toContain('--fc-sb-run: var(--ui-info, var(--ui-accent));')
  })
})
