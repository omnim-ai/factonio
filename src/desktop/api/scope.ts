// One plugin context can reach several connections and profiles (`requestScope`): what was sent, read and recorded in one
// says nothing of another, so that state is kept per scope. It waits there unchanged while another scope is in front.
import { onRequestScope, requestScope } from './host'
import { storeFor } from './locks'
import { useEffect, useState } from './runtime'

const scopes = new WeakMap<object, Map<string, object>>()

/** The stable owner of `ctx`'s state in the request scope current now: the key of every per-scope registry. */
export const scopeOf = (ctx: object): object => storeFor(scopes, ctx, requestScope() ?? '', () => ({}))

/** `requestScope`, re-rendering the caller whenever it changes. */
export function useRequestScope(): string | null {
  const [, setScope] = useState(requestScope)
  useEffect(() => {
    const update = () => { setScope(requestScope()) }
    update()
    return onRequestScope(update)
  }, [])
  return requestScope()
}

/** `scopeOf`, re-rendering the caller whenever the request scope changes. */
export function useScopeOf(ctx: object): object {
  useRequestScope()
  return scopeOf(ctx)
}
