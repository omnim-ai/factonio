// The Workstreams tab's route state (spec URL scheme): list filters `status`, `repo`, and the Inspector's
// `ws`, `unit`, `stage`. Read through `readRoute`, written through `navigatePage`.
import { navigatePage, readRoute } from '../../api/routes'
import { useRouted } from './data'

export interface WsRoute {
  readonly status: string | null
  readonly repo: string | null
  readonly ws: string | null
  readonly unit: string | null
  readonly stage: string | null
}

export type Go = (next: Partial<WsRoute>) => void

const FIELDS = ['status', 'repo', 'ws', 'unit', 'stage'] as const

const decode = (key: string): WsRoute => {
  const [status = null, repo = null, ws = null, unit = null, stage = null] = JSON.parse(key) as (string | null)[]
  return { status, repo, ws, unit, stage }
}

/** Route-owned state: a click shows at once (local mirror) and writes the route; a later route change wins. */
export function useWorkstreamsRoute(): [WsRoute, Go] {
  const r = readRoute()
  const [key, setKey] = useRouted(JSON.stringify(FIELDS.map(f => r[f])))
  const route = decode(key)
  const go: Go = next => {
    const merged = { ...route, ...next }
    setKey(JSON.stringify(FIELDS.map(f => merged[f])))
    navigatePage({ tab: 'workstreams', ...merged })
  }
  return [route, go]
}
