import { useQuery } from '@tanstack/react-query'
import axios from 'axios'
import { apiClient } from '@/lib/api-client'
import type {
  TaskDiffEnrichmentResponse,
  TaskDiffResponse,
} from '@/types/api'

// --------------------------------------------------------------------------- #
// useTaskDiff / useTaskDiffEnrichment — TanStack Query hooks for the         #
// task-workspace-service thin proxies (T-WD-007/008, ADR-034).               #
//                                                                             #
// ETag round-trip: each successful response carries an ``etag`` we hold on   #
// to inside React Query's cache key.  Subsequent fetches send it as          #
// ``If-None-Match`` so the gateway can reply 304-equivalent (proto's        #
// ``not_modified=true``) without shipping the body again.  We collapse      #
// 304 into the previously cached body before returning to the UI so         #
// consumers can render unconditionally — they never see ``not_modified``    #
// surfacing as missing fields.                                                #
// --------------------------------------------------------------------------- #


const taskDiffQueryKey = (taskId: string) =>
  ['workspace', 'task', taskId, 'diff'] as const
const taskDiffEnrichmentQueryKey = (taskId: string) =>
  ['workspace', 'task', taskId, 'diff-enrichment'] as const


export interface UseTaskDiffOptions {
  /** Append untracked files as synthetic ``new file`` diffs.  Defaults true
   *  (workspace AI runners commonly create files). */
  includeUntracked?: boolean
  /** Override the diff anchor.  Empty falls back to ``task.base_commit``. */
  baseCommit?: string
  /** Ask for ONE commit's own diff instead of the working-tree range.  Bare
   *  hex (7-40 chars); the agent refuses revision expressions.  When set the
   *  response carries that commit's files and no timeline — the timeline is
   *  what the operator clicked FROM, so it is already on screen.
   *
   *  It belongs in the query key, and in the server's cache key too: without
   *  it the commit view and the working-tree view of one task would share an
   *  entry, because ``head_sha`` and ``working_tree_hash`` do not move when
   *  you merely ask about an older commit. */
  commitSha?: string
  /** Measure the diff against HEAD (``git diff HEAD``) instead of the task
   *  anchor — what the NEXT commit would contain.
   *
   *  This is what the "Working tree" scope reads. Filtering the base-anchored
   *  file list by ``in_working_tree`` narrows the LIST correctly but leaves
   *  the diff BODY cumulative, so a file that a task commit touched AND that
   *  is dirty now would show a diff wider than the scope claims — which is the
   *  operator's original complaint, narrowed to a subset of files.
   *
   *  A response in this mode carries NO commit timeline and
   *  ``commits_ahead = -1``: measuring "unpushed" against HEAD would answer
   *  `HEAD..HEAD` = 0 on a branch the remote has never seen. Read those from
   *  the base-anchored query instead. */
  workingTreeOnly?: boolean
  /** TanStack Query enabled gate — typically tied to ``mode === 'files'``. */
  enabled?: boolean
}


export function useTaskDiff(
  taskId: string | undefined,
  options: UseTaskDiffOptions = {},
) {
  const {
    includeUntracked = true,
    baseCommit = '',
    commitSha = '',
    workingTreeOnly = false,
    enabled = true,
  } = options
  return useQuery<TaskDiffResponse>({
    queryKey: [
      ...taskDiffQueryKey(taskId ?? ''),
      { includeUntracked, baseCommit, commitSha, workingTreeOnly },
    ],
    queryFn: async ({ signal, client, queryKey }) => {
      if (!taskId) throw new Error('taskId is required')
      // Reuse the etag from the prior successful response — TanStack
      // hands us the previous data on background refetches via
      // ``getQueryData``.  Empty etag on first fetch is fine; the
      // gateway treats it as «no If-None-Match».
      const previous = client.getQueryData<TaskDiffResponse>(queryKey)
      const headers: Record<string, string> = {}
      if (previous?.etag) headers['If-None-Match'] = previous.etag
      const params = new URLSearchParams()
      params.set('include_untracked', String(includeUntracked))
      if (baseCommit) params.set('base_commit', baseCommit)
      if (commitSha) params.set('commit_sha', commitSha)
      if (workingTreeOnly) params.set('working_tree_only', 'true')
      try {
        const resp = await apiClient.get<TaskDiffResponse>(
          `/tasks/${encodeURIComponent(taskId)}/diff?${params.toString()}`,
          { headers, signal },
        )
        // Server replied with ``not_modified=true`` and a stripped
        // body.  Collapse: keep the previous body fields, refresh the
        // identity bits.  Consumers see one consistent snapshot.
        if (resp.data.not_modified && previous) {
          return { ...previous, ...resp.data, raw_diff: previous.raw_diff, files: previous.files }
        }
        return resp.data
      } catch (err) {
        // Some servers translate ``If-None-Match`` matches to a real
        // HTTP 304 even though our protocol uses 200 + not_modified.
        // Be defensive — treat 304 the same way as ``not_modified=true``.
        if (axios.isAxiosError(err) && err.response?.status === 304 && previous) {
          return previous
        }
        throw err
      }
    },
    enabled: enabled && Boolean(taskId),
    // The diff identity is content-hashed; staleness comes from a
    // task-workspace cache eviction (T-WD-010 push channel) or a
    // user-driven refresh (mode switch).  5 s gives the user a fresh
    // view on tab-switch without hammering the gateway during a single
    // session.
    staleTime: 5_000,
  })
}


export interface UseTaskDiffEnrichmentOptions {
  enabled?: boolean
}


export function useTaskDiffEnrichment(
  taskId: string | undefined,
  options: UseTaskDiffEnrichmentOptions = {},
) {
  const { enabled = true } = options
  return useQuery<TaskDiffEnrichmentResponse>({
    queryKey: taskDiffEnrichmentQueryKey(taskId ?? ''),
    queryFn: async ({ signal, client, queryKey }) => {
      if (!taskId) throw new Error('taskId is required')
      const previous = client.getQueryData<TaskDiffEnrichmentResponse>(queryKey)
      const headers: Record<string, string> = {}
      if (previous?.etag) headers['If-None-Match'] = previous.etag
      try {
        const resp = await apiClient.get<TaskDiffEnrichmentResponse>(
          `/tasks/${encodeURIComponent(taskId)}/diff/enrichment`,
          { headers, signal },
        )
        // not_modified carries identity only; the body — `degraded` too, since its markers
        // qualify the body on screen — is the one we hold. knowledge/note/7edf9e3947784a98984ec5784a5278ff
        if (resp.data.not_modified && previous) {
          const { head_sha, working_tree_hash, etag, not_modified } = resp.data
          return { ...previous, head_sha, working_tree_hash, etag, not_modified }
        }
        return resp.data
      } catch (err) {
        if (axios.isAxiosError(err) && err.response?.status === 304 && previous) {
          return previous
        }
        throw err
      }
    },
    enabled: enabled && Boolean(taskId),
    staleTime: 5_000,
  })
}
