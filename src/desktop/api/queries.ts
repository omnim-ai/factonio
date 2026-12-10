import type { QueryClient, QueryKey, UseQueryResult } from '@hermes/plugin-sdk'

/** The slice of a query result `retryQuery` needs (feature-detected at runtime). */
export type RetryableQuery = Pick<UseQueryResult<unknown>, 'refetch'>

export function retryQuery(query: RetryableQuery | null | undefined, queryClient: QueryClient | null | undefined, queryKey: QueryKey) {
  if (typeof query?.refetch === 'function') return query.refetch()
  if (typeof queryClient?.invalidateQueries === 'function') return queryClient.invalidateQueries({ queryKey })
  return null
}
