import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { TicketProviderKey } from './ticket-providers'

// Drives Settings → Ticket Sources (ADR-056, ADR-173): the caller's own key for each
// tracker — a Redmine API key, a GitHub personal access token, a Jira API token or personal
// access token. The analogue of the forge credential hooks, but a ticketing
// credential is an address and a secret — plus, where the tracker asks for one beside the
// secret, the account it signs in as (Jira Cloud's email). The key IS the token, so there is
// no OAuth flow and nothing to disconnect on delete. The key is write-only: the GET never
// carries it, only ``has_key``; the account is no secret and comes back like the address.

export interface TicketCredentials {
  configured: boolean
  base_url: string
  /** Who the secret signs in as; '' for a tracker whose secret signs in alone. */
  account: string
  has_key: boolean
}

function credKey(provider: TicketProviderKey) {
  return ['settings', 'ticket-credentials', provider] as const
}

export function useTicketCredentials(provider: TicketProviderKey) {
  return useQuery<TicketCredentials>({
    queryKey: credKey(provider),
    queryFn: async () => {
      const resp = await apiClient.get(`/auth/ticketing/${provider}/credentials`)
      return resp.data
    },
    staleTime: 30_000,
  })
}

export interface SetTicketCredentialsVars {
  base_url: string
  api_key: string
  account: string
}

export function useSetTicketCredentials(provider: TicketProviderKey) {
  const qc = useQueryClient()
  return useMutation<TicketCredentials, Error, SetTicketCredentialsVars>({
    mutationFn: async ({ base_url, api_key, account }) => {
      const resp = await apiClient.put(`/auth/ticketing/${provider}/credentials`, {
        base_url,
        api_key,
        account,
      })
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: credKey(provider) })
    },
  })
}

export function useDeleteTicketCredentials(provider: TicketProviderKey) {
  const qc = useQueryClient()
  return useMutation<{ deleted: boolean }, Error, void>({
    mutationFn: async () => {
      const resp = await apiClient.delete(`/auth/ticketing/${provider}/credentials`)
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: credKey(provider) })
    },
  })
}

// The key-level probe. ticketing-service never raises for a bad/missing key — it returns
// the TicketSourceStatus vocabulary (OK / NO_CREDENTIAL / UNAUTHORIZED / FORBIDDEN /
// NOT_FOUND / UNREACHABLE) with a self-contained operator sentence, which the gateway
// passes straight through.
export interface TestTicketResult {
  status: string
  operational: boolean
  message: string
}

export function useTestTicketConnection(provider: TicketProviderKey) {
  return useMutation<TestTicketResult, Error, void>({
    mutationFn: async () => {
      const resp = await apiClient.post(`/auth/ticketing/${provider}/credentials/test`)
      return resp.data
    },
  })
}
