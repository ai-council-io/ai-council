import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type {
  ForgeConnection,
  ForgeConnectionsResponse,
  ForgeProvider,
} from '@/types/api'

// Drives Settings → Git Forges (T1.6, ADR-024).  The connect action is
// a top-level browser navigation, not a mutation — returning a full URL
// lets the caller stay in control of the redirect moment.

export function useForgeConnections() {
  return useQuery<ForgeConnectionsResponse>({
    queryKey: ['settings', 'forge-connections'],
    queryFn: async () => {
      const resp = await apiClient.get('/auth/forge/connections')
      return resp.data
    },
    staleTime: 30_000,
  })
}

// T1.11.d: probe whether each forge provider has its OAuth App
// credentials set in ``system_config``.  Used to render a "Provider
// not yet configured — contact your Council admin" banner BEFORE the
// user clicks Connect (otherwise the click would surface as a raw
// 412 mid-redirect).
export interface ProvidersStatusEntry {
  provider: ForgeProvider
  configured: boolean
  /** Where this deployment expects the forge to send people back
   *  (`forge_redirect_uri` on the gateway): a GitHub App's Callback URL and Setup URL. */
  callback_url: string
}

export interface ProvidersStatusResponse {
  providers: ProvidersStatusEntry[]
}

// Named so a write that changes the answer can refetch it (the GitHub App fields in
// DeploymentConfigSection): the install button reads THIS query, not the config list.
export const FORGE_PROVIDERS_STATUS_QUERY_KEY = ['settings', 'forge-providers-status'] as const

export function useForgeProvidersStatus() {
  return useQuery<ProvidersStatusResponse>({
    queryKey: FORGE_PROVIDERS_STATUS_QUERY_KEY,
    queryFn: async () => {
      const resp = await apiClient.get('/auth/forge/providers/status')
      return resp.data
    },
    // 60s — matches the SystemConfigReader TTL on the forge-service
    // side, so admin-flipped credentials propagate to the badge in
    // about that timeframe regardless of which side caches first.
    staleTime: 60_000,
  })
}

/** Begin an OAuth connection by asking api-gateway for the provider's
 *  authorize URL, then navigate the browser there.
 *
 *  We can't do a one-shot ``window.location = '/api/v1/auth/forge/{p}/start?...'``
 *  because the start endpoint requires the caller's JWT (the oauth_state
 *  row is bound to ``user_id``) and a top-level browser navigation
 *  doesn't carry the Authorization header. The two-step pattern —
 *  authenticated GET that returns ``{authorize_url}`` followed by
 *  ``window.location.href = authorize_url`` — keeps auth on the API
 *  hop and lets the browser navigate directly to the provider.
 *
 *  The callback path is public (see api-gateway PUBLIC_PATHS), so the
 *  return trip from the provider lands without auth too.
 */
export async function startForgeFlow(
  provider: ForgeProvider,
  nextUrl = '/settings/forges',
): Promise<void> {
  const resp = await apiClient.get<{ authorize_url: string }>(
    `/auth/forge/${provider}/start`,
    { params: { next: nextUrl } },
  )
  if (!resp.data.authorize_url) {
    throw new Error('forge-service returned no authorize_url')
  }
  window.location.href = resp.data.authorize_url
}

export interface DisconnectForgeVars {
  provider: ForgeProvider
  // Required for GitHub (per-installation), ignored for a forge with one connection per person.
  installation_id?: string
}

export function useDisconnectForge() {
  const qc = useQueryClient()
  return useMutation<{ was_connected: boolean }, Error, DisconnectForgeVars>({
    mutationFn: async ({ provider, installation_id }) => {
      const params = new URLSearchParams()
      if (installation_id) {
        params.set('installation_id', installation_id)
      }
      const qs = params.toString()
      const url = `/auth/forge/${provider}/disconnect${qs ? `?${qs}` : ''}`
      const resp = await apiClient.post(url)
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['settings', 'forge-connections'] })
    },
  })
}

// --------------------------------------------------------------------------- #
// Per-user OAuth application credentials (M5)                                  #
// --------------------------------------------------------------------------- #
//
// Distinct from the operator-global ``forge.*`` system_config keys managed
// under /admin/forge-providers: these credentials live PER USER and let a
// user bring their own OAuth application. The client secret is
// write-only — the GET response NEVER carries it, only ``has_secret``.

export interface ForgeCredentials {
  configured: boolean
  /** How the stored credential connects (ADR-213): 'oauth_app', 'personal_token', or '' with no row. */
  auth_method: string
  client_id: string
  has_secret: boolean
  base_url: string
  redirect_uri: string
  scopes: string
}

export function useForgeCredentials(provider: ForgeProvider) {
  return useQuery<ForgeCredentials>({
    queryKey: ['settings', 'forge-credentials', provider],
    queryFn: async () => {
      const resp = await apiClient.get(`/auth/forge/${provider}/credentials`)
      return resp.data
    },
    staleTime: 30_000,
  })
}

export interface SetForgeCredentialsVars {
  provider: ForgeProvider
  client_id: string
  client_secret: string
  // The instance that issued the application. Saved WITH the pair because a
  // client_id is meaningless on any other instance of its forge; the server
  // rejects an upsert without it. Omitted for GitHub, which has no per-user
  // instance (App installation model).
  base_url?: string
}

export interface SetForgeCredentialsResult {
  configured: boolean
  client_id: string
  has_secret: boolean
}

export function useSetForgeCredentials() {
  const qc = useQueryClient()
  return useMutation<SetForgeCredentialsResult, Error, SetForgeCredentialsVars>({
    mutationFn: async ({ provider, client_id, client_secret, base_url }) => {
      const resp = await apiClient.put(`/auth/forge/${provider}/credentials`, {
        client_id,
        client_secret,
        base_url: base_url ?? '',
      })
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['settings', 'forge-credentials'] })
      // Setting an app can flip the per-user provider-configured badge.
      qc.invalidateQueries({ queryKey: ['settings', 'forge-providers-status'] })
    },
  })
}

export function useDeleteForgeCredentials() {
  const qc = useQueryClient()
  return useMutation<{ deleted: boolean }, Error, { provider: ForgeProvider }>({
    mutationFn: async ({ provider }) => {
      const resp = await apiClient.delete(`/auth/forge/${provider}/credentials`)
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['settings', 'forge-credentials'] })
      qc.invalidateQueries({ queryKey: ['settings', 'forge-providers-status'] })
      // Deleting the app drops the token minted from it, so the live
      // connection list is now stale.
      qc.invalidateQueries({ queryKey: ['settings', 'forge-connections'] })
    },
  })
}

export interface ConnectForgeTokenVars {
  provider: ForgeProvider
  /** The instance the token was issued by; '' is the forge's one public address. */
  base_url: string
  /** Write-only: no response ever carries it back. */
  token: string
  /** The login the token is signed with where the forge wants one beside it — Bitbucket
   *  Cloud: the Atlassian account email; '' elsewhere. */
  token_login: string
}

/** Connect a forge with a token the person pasted (ADR-213, `PUT /auth/forge/{provider}/token`).
 *  forge-service asks the forge with the token before anything is stored; a refusal comes back as
 *  an error in the forge's words. */
export function useConnectForgeToken() {
  const qc = useQueryClient()
  return useMutation<{ connection: ForgeConnection }, Error, ConnectForgeTokenVars>({
    mutationFn: async ({ provider, ...body }) => {
      const resp = await apiClient.put(`/auth/forge/${provider}/token`, body)
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['settings', 'forge-credentials'] })
      qc.invalidateQueries({ queryKey: ['settings', 'forge-connections'] })
      qc.invalidateQueries({ queryKey: ['settings', 'forge-providers-status'] })
    },
  })
}

export interface TestForgeCredentialResult {
  ok: boolean
  error_message: string
}

// Per-user analog of the deployment-level useTestForgeConnection below: a
// dry-run that verifies the user's own OAuth app can reach the forge.
export function useTestForgeCredential() {
  return useMutation<TestForgeCredentialResult, Error, { provider: ForgeProvider }>({
    mutationFn: async ({ provider }) => {
      const resp = await apiClient.post(`/auth/forge/${provider}/credentials/test`)
      return resp.data
    },
  })
}

export interface TestConnectionResult {
  ok: boolean
  error_message: string
}

// T1.11.c.iii — deployment-level dry run, admin-only. Returns an inline
// {ok, error_message} for every credential-level outcome (not configured /
// unreachable / rejected); only genuine infra faults surface as a thrown
// error. The `/admin/forge-providers` prefix is now purely an API namespace —
// the admin PAGE that once owned it was folded into Settings → Git Forges.
export function useTestForgeConnection() {
  return useMutation<TestConnectionResult, Error, { provider: ForgeProvider }>({
    mutationFn: async ({ provider }) => {
      const resp = await apiClient.post(`/admin/forge-providers/${provider}/test`)
      return resp.data
    },
  })
}

/** One installation of the GitHub App in GitHub's words, beside Council's record (ADR-172).
 *  Mirrors the gateway's `AppInstallationView` field for field. */
export interface AppInstallation {
  installation_id: string
  account_login: string
  /** GitHub's word: "User", "Organization" or "Enterprise". */
  account_type: string
  /** "all" or "selected". */
  repository_selection: string
  /** The installation's settings page on GitHub. */
  html_url: string
  /** Epoch seconds; null when GitHub named no time. */
  installed_at: number | null
  recorded: boolean
  recorded_for_user_id: string | null
  /** Null when not recorded, or when the user could not be named. */
  recorded_for_email: string | null
  suspended: boolean
}

export interface AppInstallationList {
  installations: AppInstallation[]
  /** False when GitHub holds more installations than one read takes. */
  complete: boolean
}

export const GITHUB_APP_INSTALLATIONS_QUERY_KEY = ['settings', 'github-app-installations'] as const

/** The App's installations as GitHub lists them (admin-only). Read on open, not polled: it
 *  changes when someone installs the App, and they come back to this page through a redirect. */
export function useGitHubAppInstallations() {
  return useQuery<AppInstallationList>({
    queryKey: GITHUB_APP_INSTALLATIONS_QUERY_KEY,
    queryFn: async () => {
      const resp = await apiClient.get('/admin/forge-providers/github/installations')
      return resp.data
    },
  })
}
