import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { TicketProviderKey } from './ticket-providers'

// Drives the per-project tracker bindings on the Tickets page (ADR-056, ADR-173): users
// bind a Redmine project or a GitHub repository's issues to a Council project, choose how
// far back it imports (ADR-174), see each binding's last poll status and backlog, toggle or
// remove them, and read the per-binding ingest journal. RBAC-gated on the server (ADR-041):
// listing needs tickets:view, mutations need tickets:edit (owner/admin bypass applies) — a
// caller without the grant gets 403 (handled by the section).

// Poll verdict vocabulary (proto TicketSourceStatus.status). Empty string means
// the binding has never been polled.
export type TicketPollStatus =
  | ''
  | 'OK'
  | 'NO_CREDENTIAL'
  | 'UNAUTHORIZED'
  | 'FORBIDDEN'
  | 'NOT_FOUND'
  | 'UNREACHABLE'
  // The sync worked and the BINDING is wrong: this source's tickets distilled fine and
  // reach no code in this project (AF-148). Deliberately not grouped with the failures
  // above — sending an operator to check a healthy credential wastes their time.
  | 'CODE_MISMATCH'

export interface ProjectTicketSource {
  id: string
  project_id: string
  provider: string
  base_url: string
  project_identifier: string
  owner_id: string | null
  enabled: boolean
  last_poll_status: TicketPollStatus
  last_poll_error: string
  /** Unix seconds, or null when never polled. */
  last_polled_at: number | null
  /** What this installation's tracker statuses MEAN, keyed by numeric status id
   *  (ADR-112). `{}` means nothing is classified and every ticket falls back to the
   *  tracker's own open/closed bit — which cannot tell DONE from REJECTED. */
  status_mapping: Record<string, TicketLifecycle>
  /** The oldest update this binding imports, Unix seconds; null = the whole history. */
  import_since: number | null
  /** How far the import has got: tickets synced, distilled, waiting for distillation.
   *  null where the server did not count — never read as an empty backlog. */
  records_total: number | null
  records_distilled: number | null
  records_pending: number | null
  /** Synced by an older reading of the tracker than the one it is read with now, and read
   *  again by the sweep a bounded slice at a time (ADR-173). null where not counted, or
   *  before a poll named its reading — unknown, not zero. */
  records_to_reread: number | null
}

/** The states an operator may assign to a tracker status. Mirrors
 *  `ai_council_shared.ticket_lifecycle.LIFECYCLE_STATES`; the server refuses anything
 *  else by name, so a value added here without a home there fails loudly on save. */
export const TICKET_LIFECYCLES = [
  'open',
  'awaiting_acceptance',
  'done',
  'rejected',
] as const
export type TicketLifecycle = (typeof TICKET_LIFECYCLES)[number]

export const TICKET_LIFECYCLE_LABELS: Record<TicketLifecycle, string> = {
  open: 'Open — still work',
  awaiting_acceptance: 'Awaiting acceptance',
  done: 'Done — it happened',
  rejected: 'Rejected — it will not happen',
}

/** One status this binding's tickets actually carry. Read from the graph, not from
 *  Redmine: it needs no API key, so the editor works for a viewer whose own key would
 *  not reach that Redmine. `tickets` is how many carry it — the operator classifies
 *  the ones that matter first. */
export interface TicketStatusFacet {
  status_id: number
  status: string
  is_closed: boolean
  tickets: number
}

export interface TicketStatusesResponse {
  statuses: TicketStatusFacet[]
}

export function useTicketSourceStatuses(
  projectId: string,
  sourceId: string,
  enabled: boolean,
) {
  return useQuery<TicketStatusesResponse>({
    queryKey: ['project', projectId, 'ticket-sources', sourceId, 'statuses'],
    queryFn: async () => {
      const resp = await apiClient.get(
        `/projects/${projectId}/ticket-sources/${sourceId}/statuses`,
      )
      return resp.data
    },
    enabled,
    staleTime: 60_000,
  })
}

export function useSetTicketSourceStatusMapping(projectId: string) {
  const qc = useQueryClient()
  return useMutation<
    { updated: boolean },
    Error,
    { sourceId: string; mapping: Record<string, TicketLifecycle> }
  >({
    // A PUT of the WHOLE mapping: un-classifying a status is a real edit (it returns
    // that status to the tracker's answer) and a merge would make it unexpressible.
    mutationFn: async ({ sourceId, mapping }) => {
      const resp = await apiClient.put(
        `/projects/${projectId}/ticket-sources/${sourceId}/status-mapping`,
        { status_mapping: mapping },
      )
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: sourcesKey(projectId) })
    },
  })
}

export interface TicketSourcesResponse {
  sources: ProjectTicketSource[]
}

function sourcesKey(projectId: string) {
  return ['project', projectId, 'ticket-sources'] as const
}

export function useProjectTicketSources(projectId: string) {
  return useQuery<TicketSourcesResponse>({
    queryKey: sourcesKey(projectId),
    queryFn: async () => {
      const resp = await apiClient.get(`/projects/${projectId}/ticket-sources`)
      return resp.data
    },
    // Poll status changes out of band (the background poll writes it), so keep
    // it reasonably fresh without hammering the gateway.
    staleTime: 15_000,
    // A 403 (no tickets grant) is an expected outcome, not a transient fault, and the app-wide
    // policy already does not repeat it (`retryWhileTheAnswerCanChange`); a 5xx is repeated.
  })
}

// What a pasted link would bind, and how many tickets each horizon would bring (ADR-174).
// Nothing is stored; the tracker answers under the caller's own key, as the bind will.
export interface ResolveTicketSourceVars {
  provider: TicketProviderKey
  project_url: string
  /** Horizons to count, Unix seconds; null = the whole history. */
  since: (number | null)[]
}

export interface ResolvedTicketSource {
  base_url: string
  project_identifier: string
  /** One per requested horizon, in request order. `tickets` null = the tracker could not
   *  count it — shown as "—", never as 0. `since` null = the whole history. */
  counts: { since: number | null; tickets: number | null }[]
}

export function useResolveTicketSource(projectId: string) {
  return useMutation<ResolvedTicketSource, Error, ResolveTicketSourceVars>({
    mutationFn: async ({ provider, project_url, since }) => {
      const params = new URLSearchParams({ provider, url: project_url })
      for (const moment of since) params.append('since', String(moment ?? 0))
      const resp = await apiClient.get(`/projects/${projectId}/ticket-sources/resolve`, {
        params,
      })
      return resp.data
    },
  })
}

// One pasted link to any page of the tracker project. The server derives the tracker's
// address and the project's own identifier from it and verifies both before storing.
export interface AddTicketSourceVars {
  provider: TicketProviderKey
  project_url: string
  /** Unix seconds; null = the whole history. */
  import_since: number | null
}

export function useAddTicketSource(projectId: string) {
  const qc = useQueryClient()
  return useMutation<ProjectTicketSource, Error, AddTicketSourceVars>({
    mutationFn: async ({ provider, project_url, import_since }) => {
      const resp = await apiClient.post(`/projects/${projectId}/ticket-sources`, {
        provider,
        project_url,
        import_since,
      })
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: sourcesKey(projectId) })
    },
  })
}

// Moves how far back one binding imports. An earlier horizon makes the next sweeps fetch
// the history it uncovers; a later one removes nothing already imported. The binding comes
// back as stored.
export function useSetTicketSourceImportSince(projectId: string) {
  const qc = useQueryClient()
  return useMutation<
    ProjectTicketSource,
    Error,
    { sourceId: string; import_since: number | null }
  >({
    mutationFn: async ({ sourceId, import_since }) => {
      const resp = await apiClient.put(
        `/projects/${projectId}/ticket-sources/${sourceId}/import-since`,
        { import_since },
      )
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: sourcesKey(projectId) })
    },
  })
}

export function useSetTicketSourceEnabled(projectId: string) {
  const qc = useQueryClient()
  return useMutation<
    { updated: boolean },
    Error,
    { sourceId: string; enabled: boolean }
  >({
    mutationFn: async ({ sourceId, enabled }) => {
      const resp = await apiClient.patch(
        `/projects/${projectId}/ticket-sources/${sourceId}`,
        { enabled },
      )
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: sourcesKey(projectId) })
    },
  })
}

export function useDeleteTicketSource(projectId: string) {
  const qc = useQueryClient()
  return useMutation<{ deleted: boolean }, Error, { sourceId: string }>({
    mutationFn: async ({ sourceId }) => {
      const resp = await apiClient.delete(
        `/projects/${projectId}/ticket-sources/${sourceId}`,
      )
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: sourcesKey(projectId) })
    },
  })
}

// One append-only distill-journal row per ticket sync (admin observability).
export type TicketIngestStatus = 'distilled' | 'failed' | 'skipped'

export interface TicketIngestRun {
  id: string
  external_id: string
  ticket_subject: string
  status: TicketIngestStatus | string
  entries_written: number
  error: string
  /** Did the run that produced this row need a second pass to report a usable summary?
   *  `null` = not measured — the state of every run that predates the field, which is NOT
   *  the same statement as "no correction was needed". */
  corrected: boolean | null
  /** Passes the run cost. The price beside the signal. `null` when unmeasured. */
  attempts: number | null
  /** Unix seconds, or null. */
  started_at: number | null
  /** Unix seconds, or null. */
  finished_at: number | null
}

export interface TicketIngestRunsResponse {
  runs: TicketIngestRun[]
}

export function useTicketIngestRuns(
  projectId: string,
  sourceId: string,
  enabled: boolean,
) {
  return useQuery<TicketIngestRunsResponse>({
    queryKey: ['project', projectId, 'ticket-sources', sourceId, 'journal'],
    queryFn: async () => {
      const resp = await apiClient.get(
        `/projects/${projectId}/ticket-sources/${sourceId}/journal`,
      )
      return resp.data
    },
    enabled,
    staleTime: 10_000,
  })
}
