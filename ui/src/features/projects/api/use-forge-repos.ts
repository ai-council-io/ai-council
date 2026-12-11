import { useMutation, useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type {
  ForgeBranchesResponse,
  ForgeConnectionHealth,
  ForgeProvider,
  ForgeRepo,
  ForgeReposResponse,
} from '@/types/api'

// Thin wrappers over the api-gateway forge proxies (T1.7.a).
// Ownership note: these hooks live under `features/projects/` (not
// `features/settings/forges/`) because they feed the New-Project flow,
// not the forges settings page.  The two features can both read the
// same endpoints without sharing cache keys.

// A GitHub user can have several App installations (their account, each organisation);
// each is its own choice in the picker and lists its own repositories, so the listing names
// the installation it asks about. GitLab has none ('').
export function useForgeRepos(provider: ForgeProvider | null, installationId = '') {
  return useQuery<ForgeReposResponse>({
    queryKey: ['forge', 'repos', provider, installationId],
    queryFn: async () => {
      const resp = await apiClient.get(`/auth/forge/${provider}/repos`, {
        params: installationId ? { installation_id: installationId } : undefined,
      })
      return resp.data
    },
    enabled: Boolean(provider),
    staleTime: 60_000,
  })
}

// A repository named by a pasted link rather than picked from a listing (ADR-172): the
// forge the user is connected to is asked for it, the link itself is never fetched. The way
// to reach a public repository the App is not installed on, such as keycloak/keycloak.
export function useResolveForgeRepo(provider: ForgeProvider) {
  return useMutation<ForgeRepo, Error, string>({
    mutationFn: async (url) => {
      const resp = await apiClient.get(`/auth/forge/${provider}/repos/resolve`, {
        params: { url },
      })
      return resp.data.repo
    },
  })
}

export function useForgeBranches(
  provider: ForgeProvider | null,
  providerRepoId: string | null,
) {
  return useQuery<ForgeBranchesResponse>({
    queryKey: ['forge', 'branches', provider, providerRepoId],
    queryFn: async () => {
      // `provider_repo_id` may contain a slash (GitHub's `owner/name`).
      // encodeURIComponent turns it into %2F; FastAPI's `:path` converter
      // decodes it back to the raw form on the other side.
      const encoded = encodeURIComponent(providerRepoId ?? '')
      const resp = await apiClient.get(
        `/auth/forge/${provider}/repos/${encoded}/branches`,
      )
      return resp.data
    },
    enabled: Boolean(provider) && Boolean(providerRepoId),
    staleTime: 30_000,
    // A re-auth-required failure (409 from the gateway) won't recover until the user reconnects,
    // and the UI surfaces the CTA from the first error: the app-wide policy does not repeat a 409
    // (`retryWhileTheAnswerCanChange`), while a forge that is merely down (5xx) is asked again.
  })
}

/**
 * Live liveness of the user's forge token. Unlike the connections list (which
 * only says a row exists), this probes the credential server-side and returns
 * `ok` / `reauth_required` / `unreachable` so Settings → Git Forges can show an
 * honest state. `null` provider disables the query.
 */
export function useForgeConnectionHealth(provider: ForgeProvider | null) {
  return useQuery<ForgeConnectionHealth>({
    queryKey: ['forge', 'connection-health', provider],
    queryFn: async () => {
      const resp = await apiClient.get(`/auth/forge/${provider}/connection-health`)
      return resp.data
    },
    enabled: Boolean(provider),
    // Re-check on focus so a just-reconnected token flips the badge to ok.
    staleTime: 30_000,
    retry: false,
  })
}
