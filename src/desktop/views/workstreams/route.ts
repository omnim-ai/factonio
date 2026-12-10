// The Workstreams tab's route state (spec URL scheme): list filters `status`, `repo`, and the Inspector's
// `ws`, `unit`, `stage`. Read through `useRoute`, written through `navigatePage`.
import { navigatePage, useRoute } from '../../api/routes'

export interface WsRoute {
  readonly status: string | null
  readonly repo: string | null
  readonly ws: string | null
  readonly unit: string | null
  readonly stage: string | null
}

export type Go = (next: Partial<WsRoute>) => void

/** The route is the only state: a click writes it and the tab re-renders from it. */
export function useWorkstreamsRoute(): [WsRoute, Go] {
  const { status, repo, ws, unit, stage } = useRoute()
  const route: WsRoute = { status, repo, ws, unit, stage }
  const go: Go = next => navigatePage({ tab: 'workstreams', ...route, ...next })
  return [route, go]
}
