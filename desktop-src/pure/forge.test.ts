import { describe, expect, test } from 'bun:test'
import { cardChangeUrl, changeLabel, changeUrl, changeUrlRepo, forgeId, forgeLinks, forgeLinksBySlug, forgeName, repoForgeText, issueUrl } from './forge'

const GH = { forge: 'github', repo: 'acme/app', url: 'https://github.com/acme/app' }
const GL = { forge: 'gitlab', repo: 'grp/sub/app', url: 'https://gitlab.internal:8443/grp/sub/app' }

describe('forgeId / forgeName', () => {
  test('only the three registered forges are known; anything else is null, never guessed', () => {
    expect(['github', 'gitlab', 'local'].map(forgeId)).toEqual(['github', 'gitlab', 'local'])
    expect(['GitHub', 'gitea', '', null, undefined, 1].map(forgeId)).toEqual([null, null, null, null, null, null])
    expect(['github', 'gitlab', 'local', 'gitea'].map(forgeName)).toEqual(['GitHub', 'GitLab', 'Local', null])
  })
})

describe('forgeLinks', () => {
  test('a remote forge links from its own registered web url (trailing slash and .git dropped)', () => {
    expect(forgeLinks(GH)).toEqual({ forge: 'github', repo: 'acme/app', base: 'https://github.com/acme/app' })
    expect(forgeLinks(GL)).toEqual({ forge: 'gitlab', repo: 'grp/sub/app', base: 'https://gitlab.internal:8443/grp/sub/app' })
    for (const url of ['https://github.com/acme/app.git/', 'https://github.com/acme/app/', 'https://github.com/acme/app//', 'https://github.com/acme/app.git']) {
      expect(forgeLinks({ ...GH, url })?.base).toBe('https://github.com/acme/app')
    }
  })

  test('local, unknown or missing forges and missing / unsafe urls never link', () => {
    for (const r of [{ ...GH, forge: 'local' }, { ...GH, forge: 'gitea' }, { ...GH, forge: undefined }, { ...GH, url: null }, { ...GH, url: 'http://github.com/acme/app' },
      { ...GH, url: 'javascript:alert(1)' }, { ...GH, url: 'https://github.com/acme/other' }, { ...GH, url: 'https://github.com/xacme/app' }, { ...GH, repo: '' }, { ...GH, repo: 'holdout/app' }, null, undefined]) {
      expect(forgeLinks(r)).toBeNull()
    }
  })
})

describe('changeUrl / issueUrl / changeLabel', () => {
  const gh = forgeLinks(GH)
  const gl = forgeLinks(GL)

  test('numbered changes and issues use each forge\'s own path, including nested GitLab groups and host:port', () => {
    expect(changeUrl(gh, 12)).toBe('https://github.com/acme/app/pull/12')
    expect(issueUrl(gh, 7)).toBe('https://github.com/acme/app/issues/7')
    expect(changeUrl(gl, 12)).toBe('https://gitlab.internal:8443/grp/sub/app/-/merge_requests/12')
    expect(issueUrl(gl, 7)).toBe('https://gitlab.internal:8443/grp/sub/app/-/issues/7')
  })

  test('no link base or a non-positive-integer id yields no url (never a github.com fallback)', () => {
    for (const n of [0, -1, 1.5, '12', null, Number.MAX_SAFE_INTEGER + 2]) {
      expect(changeUrl(gh, n)).toBeNull()
      expect(issueUrl(gh, n)).toBeNull()
    }
    expect(changeUrl(null, 12)).toBeNull()
    expect(issueUrl(forgeLinks({ ...GH, forge: 'local' }), 12)).toBeNull()
  })

  test('labels follow the forge vocabulary', () => {
    expect([changeLabel(gh, 3), changeLabel(gl, 3), changeLabel(null, 3)]).toEqual(['PR #3', 'MR !3', 'Change #3'])
  })
})

describe('changeUrlRepo', () => {
  test('names the repository path of a GitHub or GitLab change url on any host', () => {
    expect(changeUrlRepo('https://github.com/o/r/pull/12')).toBe('o/r')
    expect(changeUrlRepo(' https://gitlab.com/g/sub/r/-/merge_requests/3 ')).toBe('g/sub/r')
    expect(changeUrlRepo('https://gitlab.internal:8443/g/r/-/merge_requests/3/diffs#x')).toBe('g/r')
    expect(changeUrlRepo('https://ghe.example/o/r.js/pull/1?x=1')).toBe('o/r.js')
  })

  test('anything else names no repository', () => {
    for (const s of ['https://github.com/o/r/pull/', 'https://github.com/o/pull/1', 'http://github.com/o/r/pull/1', 'https://github.com/o/r/issues/1',
      'x https://github.com/o/r/pull/1', 'https://gitlab.com/g/r/merge_requests/1', 'https://github.com/o/r/pull/1x', null, 12]) {
      expect(changeUrlRepo(s)).toBeNull()
    }
  })
})

describe('cardChangeUrl', () => {
  const PR = { repo: 'acme/app', number: 4, url: 'https://github.com/acme/app/pull/4' }
  test('only the canonical change url links; a null or absent change never falls back to the legacy pr url', () => {
    const card = (o: object) => ({ pr: PR, ...o }) as Parameters<typeof cardChangeUrl>[0]
    expect(cardChangeUrl(card({ change: { url: 'https://gitlab.com/g/r/-/merge_requests/4' } }))).toBe('https://gitlab.com/g/r/-/merge_requests/4')
    expect(cardChangeUrl(card({ change: { forge: 'local', change_id: 4, url: null } }))).toBeNull()
    expect(cardChangeUrl(card({}))).toBeNull()
    expect(cardChangeUrl(card({ change: null }))).toBeNull()
  })

  test('unsafe or missing urls yield none', () => {
    expect(cardChangeUrl({ change: { url: 'http://x/y/pull/1' } })).toBeNull()
    expect(cardChangeUrl({ change: { url: 'javascript:alert(1)' } })).toBeNull()
    expect(cardChangeUrl({})).toBeNull()
    expect(cardChangeUrl(null)).toBeNull()
  })
})

describe('forgeLinksBySlug', () => {
  test('keys each remote-forge repository by lower-cased slug and path; local and broken entries are absent', () => {
    const m = forgeLinksBySlug([{ ...GH, slug: 'Acme-App' }, { ...GL, slug: 'grp-sub-app' }, { slug: 'local-x', forge: 'local', repo: 'local/x', url: null }, { ...GH, slug: 'bad', url: null }, null])
    expect([...m.keys()]).toEqual(['acme/app', 'acme-app', 'grp/sub/app', 'grp-sub-app'])
    expect(m.get('acme-app')?.base).toBe('https://github.com/acme/app')
    expect(m.get('grp-sub-app')?.forge).toBe('gitlab')
    expect(forgeLinksBySlug([{ ...GH, slug: '' }]).size).toBe(1)
    expect(forgeLinksBySlug([{ ...GH, slug: 5 }]).size).toBe(1)
  })
})

describe('repoForgeText', () => {
  test('names the forge and any self-hosted host:port', () => {
    expect(repoForgeText({ forge: 'gitlab', host: 'gitlab.internal:8443' })).toBe('GitLab · gitlab.internal:8443')
    expect(repoForgeText({ forge: 'github', host: null })).toBe('GitHub')
    expect(repoForgeText({ forge: 'local' })).toBe('Local')
    expect(repoForgeText({ forge: null, host: ' ' })).toBe('Unknown forge')
    expect(repoForgeText(undefined)).toBe('Unknown forge')
  })
})
