import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import axios from 'axios'
import { apiClient } from '@/lib/api-client'
import type {
  AbandonTaskResponse,
  CommitTaskResponse,
  CreateMRTaskRequest,
  CreateMRTaskResponse,
  CreateTaskRequest,
  CreateTaskResponse,
  ListTasksResponse,
  PushPolicyViolationDetail,
  PushTaskRequest,
  PushTaskResponse,
  RenameTaskRequest,
  SmellDeltaViolationDetail,
  SuggestBranchNameResponse,
  SuggestCommitMessageResponse,
  Task,
} from '@/types/api'

// Drives the Workspace task surface (T4.7.b/c, ADR-025). Thin wrappers
// over the api-gateway /api/v1/tasks REST endpoints (T4.7.a). Status
// polling is left to per-task pages, which subscribe via useTask
// with their own refetchInterval — the global list query stays at a
// modest staleTime so the dashboard doesn't hammer the gateway.

const TASKS_QUERY_KEY = ['workspace', 'tasks'] as const
const taskQueryKey = (id: string) => ['workspace', 'task', id] as const

interface UseTasksOptions {
  project_id?: string
  status?: string[]
}

export function useTasks(options: UseTasksOptions = {}) {
  return useQuery<ListTasksResponse>({
    // Stable cache key per filter combo — a project-scoped list and a
    // global list share the parent ['workspace','tasks'] root so a
    // mutation can invalidate both with one prefix call.
    queryKey: [...TASKS_QUERY_KEY, options],
    queryFn: async () => {
      const params = new URLSearchParams()
      if (options.project_id) params.set('project_id', options.project_id)
      for (const s of options.status ?? []) params.append('status', s)
      const qs = params.toString()
      const resp = await apiClient.get<ListTasksResponse>(
        qs ? `/tasks?${qs}` : '/tasks',
      )
      return resp.data
    },
    staleTime: 15_000,
  })
}

export function useTask(taskId: string | undefined, refetchIntervalMs?: number) {
  return useQuery<Task>({
    queryKey: taskQueryKey(taskId ?? ''),
    queryFn: async () => {
      if (!taskId) throw new Error('taskId is required')
      const resp = await apiClient.get<Task>(`/tasks/${encodeURIComponent(taskId)}`)
      return resp.data
    },
    enabled: Boolean(taskId),
    // A page that wants live status passes e.g. 2_000 — terminal states
    // (archived/abandoned) are still polled, but at that point the row
    // doesn't change so the network cost is bounded.
    refetchInterval: refetchIntervalMs,
    // A caller that asked for a cadence is watching a task change state, and
    // that wait outlives a tab switch. Tied to the same argument rather than
    // set unconditionally: a caller polling nothing must not be given a
    // background poll it never asked for.
    refetchIntervalInBackground: refetchIntervalMs !== undefined,
    staleTime: refetchIntervalMs ? 0 : 5_000,
  })
}

export function useCreateTask() {
  const qc = useQueryClient()
  return useMutation<CreateTaskResponse, Error, CreateTaskRequest>({
    mutationFn: async (body) => {
      const resp = await apiClient.post<CreateTaskResponse>('/tasks', body)
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: TASKS_QUERY_KEY })
    },
  })
}

export function useRenameTask() {
  const qc = useQueryClient()
  return useMutation<Task, Error, { task_id: string } & RenameTaskRequest>({
    mutationFn: async ({ task_id, name }) => {
      const resp = await apiClient.patch<Task>(
        `/tasks/${encodeURIComponent(task_id)}/name`,
        { name },
      )
      return resp.data
    },
    onSuccess: (task) => {
      // Seed the per-task row directly so the H1 swaps to the new name
      // immediately; invalidate the list so the sidebar / TileBar / hub
      // pick up the rename on next paint.
      qc.setQueryData(taskQueryKey(task.id), task)
      qc.invalidateQueries({ queryKey: TASKS_QUERY_KEY })
    },
  })
}


export function useAbandonTask() {
  const qc = useQueryClient()
  return useMutation<AbandonTaskResponse, Error, { task_id: string }>({
    mutationFn: async ({ task_id }) => {
      const resp = await apiClient.post<AbandonTaskResponse>(
        `/tasks/${encodeURIComponent(task_id)}/abandon`,
      )
      return resp.data
    },
    onSuccess: (_data, { task_id }) => {
      // Invalidate both the per-task row (status flips to abandoned) and
      // the list (sidebar reorders).
      qc.invalidateQueries({ queryKey: taskQueryKey(task_id) })
      qc.invalidateQueries({ queryKey: TASKS_QUERY_KEY })
    },
  })
}

export interface SuggestCommitMessageVars {
  task_id: string
  /** Default true — workspace-task model usually wants new files in
   *  the prompt input. Caller flips false for "tracked changes only". */
  include_untracked?: boolean
  /** Per-file selection from the workspace UI's CommitBottomBar.
   *  When non-empty the agent diffs ONLY these files so the LLM
   *  message describes exactly what `git commit` will record.
   *  Empty / omitted = legacy "whole working tree" behaviour. */
  paths?: string[]
}

export function useSuggestCommitMessage() {
  // Drives the «Generate Message» button on the workspace commit bottom bar
  // (T8.2.c). Single thin POST → /tasks/{id}/suggest-commit-message which
  // forwards to rag-service. No cache-invalidation here: the response is a
  // draft string that lives in component-local state until the operator
  // hits Commit (T8.2.d) — there is no server-side row to refresh.
  return useMutation<SuggestCommitMessageResponse, Error, SuggestCommitMessageVars>({
    mutationFn: async ({ task_id, include_untracked = true, paths }) => {
      const params = new URLSearchParams()
      // Always send the param so server defaults can drift without
      // ambiguity — matches the existing /tasks query-arg convention.
      params.set('include_untracked', String(include_untracked))
      const body = paths && paths.length > 0 ? { paths } : {}
      const resp = await apiClient.post<SuggestCommitMessageResponse>(
        `/tasks/${encodeURIComponent(task_id)}/suggest-commit-message?${params.toString()}`,
        body,
      )
      return resp.data
    },
  })
}

export function useSuggestBranchName() {
  // Drives the «suggest» button next to the new-branch input in the New Task
  // dialog. Single thin POST → /tasks/suggest-branch-name → orchestrator
  // SuggestBranchName (the task does not exist yet, so the op is keyed by the
  // title alone — no task row, no VM). No cache-invalidation: the draft goes
  // straight into the dialog's newBranchName state; there is no server row.
  return useMutation<SuggestBranchNameResponse, Error, { task_title: string }>({
    mutationFn: async ({ task_title }) => {
      const resp = await apiClient.post<SuggestBranchNameResponse>(
        '/tasks/suggest-branch-name',
        { task_title },
      )
      return resp.data
    },
  })
}

export interface CommitTaskVars {
  task_id: string
  message: string
  /** Optional explicit staging set: repo-relative paths the operator
   *  picked for this commit. When undefined / empty, the agent stages
   *  everything (`git add -A`); when non-empty, only those paths land
   *  in the commit (the rest stay dirty in the working tree). */
  staged_paths?: string[]
}

export function useCommitTask() {
  // Drives the «Commit» button on the workspace commit bottom bar
  // (T8.2.d.1.d). Single thin POST → /tasks/{id}/commit which forwards
  // to rag-service → council-agent → `git add … && git commit -m … [-S]`.
  // On success, invalidates the per-task query so the sidebar status
  // row picks up any post-commit state changes (e.g. base_commit
  // refresh from the workflow). The list query stays untouched —
  // commit doesn't move a task between status buckets.
  const qc = useQueryClient()
  return useMutation<CommitTaskResponse, Error, CommitTaskVars>({
    mutationFn: async ({ task_id, message, staged_paths }) => {
      // Drop the field entirely when empty so the request stays
      // shape-compatible with older gateways during the rollout.
      const body: { message: string; staged_paths?: string[] } = { message }
      if (staged_paths && staged_paths.length > 0) {
        body.staged_paths = staged_paths
      }
      const resp = await apiClient.post<CommitTaskResponse>(
        `/tasks/${encodeURIComponent(task_id)}/commit`,
        body,
      )
      return resp.data
    },
    onSuccess: (_data, { task_id }) => {
      qc.invalidateQueries({ queryKey: taskQueryKey(task_id) })
    },
  })
}

export interface PushTaskVars {
  task_id: string
  body: PushTaskRequest
}

/**
 * Error thrown by the push mutation when the policy gate refuses
 * the push (HTTP 412).  Carries the structured detail so the UI
 * can render the per-reason confirmation modal without parsing the
 * raw error message.
 *
 * Two distinct `detail.type` values:
 *
 *   * ``"policy_blocked"`` — BLOCK reasons cannot be confirmed away
 *     (force-push disallowed, etc).  UI shows disabled Push card.
 *   * ``"confirmations_missing"`` — operator hasn't ticked every
 *     required reason.  UI shows checkbox-per-reason modal.
 *
 * Non-412 errors (404, 503, 500, ...) come through as plain
 * ``Error`` per the default axios behaviour — caller switches on
 * ``err instanceof PushPolicyViolationError`` to pick render path.
 */
export class PushPolicyViolationError extends Error {
  readonly detail: PushPolicyViolationDetail

  constructor(detail: PushPolicyViolationDetail) {
    super(detail.message || 'push refused by policy')
    this.name = 'PushPolicyViolationError'
    this.detail = detail
  }
}

/**
 * Type-guard for the 412 detail body shape.  Defends against an
 * api-gateway 412 with a non-conforming body (the wire-format
 * fallback path that returns a raw string instead of the object).
 * In that case we throw a plain Error and let the UI surface the
 * raw text without crashing on a missing field.
 */
function isPolicyViolationDetail(
  data: unknown,
): data is PushPolicyViolationDetail {
  if (!data || typeof data !== 'object') return false
  const d = data as Record<string, unknown>
  return (
    (d.type === 'policy_blocked' || d.type === 'confirmations_missing') &&
    Array.isArray(d.reasons) &&
    typeof d.message === 'string'
  )
}

/**
 * Sibling error class for the T-WD-011 pre-MR critical-smell gate.
 * Distinct from {@link PushPolicyViolationError} — they have different
 * vocabulary (smell severity vs branch-protection reasons) and no
 * override semantics (smells are structural defects).  Carries the
 * per-smell list so the modal can render `smell_type`, `severity`,
 * `description`, `file_path`, and `entity_fqn` without re-parsing the
 * wire format.
 */
export class SmellDeltaViolationError extends Error {
  readonly detail: SmellDeltaViolationDetail

  constructor(detail: SmellDeltaViolationDetail) {
    super(detail.message || 'push refused by critical smells')
    this.name = 'SmellDeltaViolationError'
    this.detail = detail
  }
}

function isSmellDeltaViolationDetail(
  data: unknown,
): data is SmellDeltaViolationDetail {
  if (!data || typeof data !== 'object') return false
  const d = data as Record<string, unknown>
  return (
    d.type === 'smell_delta_violation' &&
    Array.isArray(d.violations) &&
    typeof d.message === 'string'
  )
}

export function useTaskPush() {
  // Drives the «Push» button on the workspace commit bottom bar
  // (T8.3.5.b).  Single thin POST → /tasks/{id}/push which forwards
  // through rag-service → policy gate → council-agent → `git push`.
  // On success, invalidates the per-task query so any future Create
  // MR (T8.4) affordance can pick up the new pushed_sha.  The list
  // query stays untouched — push doesn't move the task between
  // status buckets (that lands when the operator opens an MR).
  //
  // 412 handling: extract the structured `detail` body and throw
  // it as ``PushPolicyViolationError`` so the calling component can
  // discriminate the two violation subtypes via instanceof.  Non-
  // 412 errors propagate as plain Error per the axios default.
  const qc = useQueryClient()
  return useMutation<PushTaskResponse, Error, PushTaskVars>({
    mutationFn: async ({ task_id, body }) => {
      try {
        const resp = await apiClient.post<PushTaskResponse>(
          `/tasks/${encodeURIComponent(task_id)}/push`,
          body,
        )
        return resp.data
      } catch (err) {
        if (axios.isAxiosError(err) && err.response?.status === 412) {
          // FastAPI wraps the structured body in `{detail: {...}}`.
          const detail = (err.response.data as { detail?: unknown })?.detail
          // T-WD-011 — pre-MR critical-smell gate.  Sibling shape +
          // sibling error class so the calling component routes to
          // SmellDeltaModal in the bottom bar.
          if (isSmellDeltaViolationDetail(detail)) {
            throw new SmellDeltaViolationError(detail)
          }
          if (isPolicyViolationDetail(detail)) {
            throw new PushPolicyViolationError(detail)
          }
        }
        throw err
      }
    },
    onSuccess: (_data, { task_id }) => {
      qc.invalidateQueries({ queryKey: taskQueryKey(task_id) })
      // The diff too, and it is not decoration.  A push moves the REMOTE,
      // not the working tree: ``head_sha`` and ``working_tree_hash`` are
      // unchanged, so task-workspace-service's cache key is unchanged and
      // it would keep serving the pre-push body — with its unpushed count
      // and its per-commit ``pushed=false`` flags — for the whole hour of
      // the TTL.  rag-service evicts the server-side entry after a
      // successful push; this drops the browser's copy of the same answer.
      // The prefix matches every scope/commit variant of the key.
      qc.invalidateQueries({
        queryKey: ['workspace', 'task', task_id, 'diff'],
      })
    },
  })
}


export interface CreateMRTaskVars {
  task_id: string
  body: CreateMRTaskRequest
}

export function useCreateMRTask() {
  // Drives the «Create MR» button on the workspace push station
  // (T8.4).  Single thin POST → /tasks/{id}/create-mr which forwards
  // to rag-service → forge.create_mr → state.SetTaskMR + UpdateTask
  // status="submitted" + audit row.  On success, invalidates the
  // per-task query so the sidebar status row picks up the new
  // submitted state + MR badge, and the global tasks list (sidebar
  // ordering may shift as the task moves into the «submitted»
  // bucket).
  const qc = useQueryClient()
  return useMutation<CreateMRTaskResponse, Error, CreateMRTaskVars>({
    mutationFn: async ({ task_id, body }) => {
      const resp = await apiClient.post<CreateMRTaskResponse>(
        `/tasks/${encodeURIComponent(task_id)}/create-mr`,
        body,
      )
      return resp.data
    },
    onSuccess: (_data, { task_id }) => {
      qc.invalidateQueries({ queryKey: taskQueryKey(task_id) })
      qc.invalidateQueries({ queryKey: TASKS_QUERY_KEY })
    },
  })
}


export function useDeleteTask() {
  const qc = useQueryClient()
  return useMutation<void, Error, { task_id: string }>({
    mutationFn: async ({ task_id }) => {
      await apiClient.delete(`/tasks/${encodeURIComponent(task_id)}`)
    },
    onSuccess: (_data, { task_id }) => {
      // Hard-remove the per-task cache slot — the row is gone, any
      // future ``useTask(id)`` consumer would otherwise render stale
      // data until the next manual refetch. ``invalidateQueries``
      // alone keeps the cache entry around (just marks it stale), so
      // we use ``removeQueries`` for the per-task key explicitly.
      qc.removeQueries({ queryKey: taskQueryKey(task_id) })
      qc.invalidateQueries({ queryKey: TASKS_QUERY_KEY })
    },
  })
}
