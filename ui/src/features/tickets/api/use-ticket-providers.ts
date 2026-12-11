/**
 * The trackers this installation reads — asked of the server, not read off the mirror (ADR-230).
 *
 * `ticket-providers.ts` names every tracker Council knows; which of them this build can READ is
 * ticketing-service's (`GET /auth/ticketing/providers`). A page that offers trackers offers only
 * these, so a tracker the build has no adapter for is never offered for a credential or a binding.
 */
import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import { ticketProvider, type TicketProviderSpec } from './ticket-providers'

export const TICKET_PROVIDERS_QUERY_KEY = ['ticketing', 'providers'] as const

export function useTicketProviders() {
  return useQuery<string[]>({
    queryKey: TICKET_PROVIDERS_QUERY_KEY,
    queryFn: async () => {
      const resp = await apiClient.get('/auth/ticketing/providers')
      return resp.data.providers
    },
    // What a build reads changes only when the service is replaced.
    staleTime: 5 * 60_000,
  })
}

/** The specs of the trackers the server named, in its order. A key this UI has no spec for is
 *  left out: there is nothing to draw it with. */
export function namedTrackers(keys: readonly string[]): TicketProviderSpec[] {
  return keys.flatMap((key) => {
    const spec = ticketProvider(key)
    return spec ? [spec] : []
  })
}

/** The trackers this installation reads, as specs; none while the answer is on its way or did not
 *  come — a sentence built from them then speaks of no tracker rather than of every one. */
export function useNamedTrackers(): TicketProviderSpec[] {
  const trackers = useTicketProviders()
  return trackers.data ? namedTrackers(trackers.data) : []
}
