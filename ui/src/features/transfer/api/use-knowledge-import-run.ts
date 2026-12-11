import { useQuery, useQueryClient } from '@tanstack/react-query'

import { apiClient } from '@/lib/api-client'

/**
 * Reading back a dispatched knowledge import or copy (ADR-215).
 *
 * `POST /projects/{id}/import-knowledge` and `POST /projects/{source}/copy-selection` answer with
 * a RUN, not with what the import did: an import grows with the bundle (3 361 entries took longer
 * than any request may stay open), so the work runs on the server and this hook reads it back from
 * `GET /projects/{target}/knowledge-import-runs/{run_id}` until it stops running.
 *
 * The run lives in rag-service's memory. `UNKNOWN` means the service has no record of it — it
 * restarted, or the run ended over an hour ago — and the remedy is the same upload again: entries
 * already written come back as unchanged.
 */

/**
 * The states the wire can carry, by NAME — a mirror of
 * `proto/ai_council/rag/v1/rag.proto::KnowledgeImportRunState`, held to it by
 * `tests/unit/test_contracts/test_every_run_state_reaches_the_screen.py`.
 */
export const RUN_RUNNING = 'RUNNING'
export const RUN_COMPLETED = 'COMPLETED'
export const RUN_FAILED = 'FAILED'
export const RUN_UNKNOWN = 'UNKNOWN'
export const RUN_UNDETERMINED = 'UNDETERMINED'

/** What one import did — `ImportProjectKnowledgeResult`, field for field, as the gateway sends it. */
export interface KnowledgeImportResult {
  imported_conventions: number
  imported_knowledge: number
  renamed_conventions: number
  renamed_knowledge: number
  placeholder_users_created: number
  missing_authors: number
  unchanged_conventions: number
  unchanged_knowledge: number
  adopted_conventions: number
  adopted_knowledge: number
  indexed_knowledge: number
  index_failures: number
  relinked_knowledge: number
  knowledge_links: number
  relinked_conventions: number
  convention_links: number
  link_failures: number
  knowledge_cited_links: number
  repositories_named: boolean
  repository_renames: Record<string, string>
  unmapped_repositories: string[]
  references_rewritten: number
  references_kept_both: number
  references_left_on_unmapped: number
  /** The branch texts (revisions) the bundle carried with its entries: written, not replayed — the entry already
   *  stood here and keeps its own texts — and left out because none of their branches is in this project. */
  revisions_written: number
  revisions_not_replayed: number
  revisions_unplaced: number
}

/** What a copy did with each selected entry — `CopyProjectSelectionResult`. */
export interface CopyOutcome {
  copied: number
  updated: number
  overwritten: number
  skipped: number
  adopted: number
  unchanged: number
}

export interface KnowledgeImportRun {
  /** Empty exactly when the service has no run under the id asked for (`UNKNOWN`). */
  run_id: string
  state: string
  /** `import` (a bundle) or `copy` (a selection from another project). */
  kind: string
  phase: string
  entries_done: number
  entries_total: number
  /** Set exactly when COMPLETED. */
  result: KnowledgeImportResult | null
  /** Set exactly when a COPY is COMPLETED. */
  copy: CopyOutcome | null
  /** What stopped it — FAILED and UNDETERMINED only. */
  failure_reason: string
}

const POLL_MS = 2000

export function knowledgeImportRunKey(projectId: string, runId: string) {
  return ['knowledge-import-run', projectId, runId] as const
}

/**
 * Follow the run until it stops running. A finished run invalidates the project's knowledge and
 * conventions, so the entries it wrote appear without a manual refresh.
 */
export function useKnowledgeImportRun(projectId: string, runId: string) {
  const client = useQueryClient()
  return useQuery({
    queryKey: knowledgeImportRunKey(projectId, runId),
    enabled: !!projectId && !!runId,
    staleTime: 0,
    refetchInterval: (query) => {
      const state = query.state.data?.state
      return state === undefined || state === RUN_RUNNING ? POLL_MS : false
    },
    // An import of thousands of entries takes many minutes, and switching tabs is the ordinary
    // case: TanStack pauses `refetchInterval` on a hidden document unless told otherwise.
    refetchIntervalInBackground: true,
    queryFn: async () => {
      const { data } = await apiClient.get<KnowledgeImportRun>(
        `/projects/${projectId}/knowledge-import-runs/${runId}`,
      )
      if (data.state === RUN_COMPLETED) {
        await client.invalidateQueries({ queryKey: ['knowledge', projectId] })
        await client.invalidateQueries({ queryKey: ['conventions', projectId] })
      }
      return data
    },
  })
}

const REMEMBERED_RUN_KEY = 'ai-council-knowledge-import-run:'

/**
 * The last run started into a project, kept in this browser so a person who leaves the page during
 * a long import finds it again on return. A convenience, never the truth: the server's answer is.
 */
export function rememberedImportRun(projectId: string): string {
  try {
    return window.localStorage.getItem(REMEMBERED_RUN_KEY + projectId) ?? ''
  } catch {
    return ''
  }
}

export function rememberImportRun(projectId: string, runId: string): void {
  try {
    window.localStorage.setItem(REMEMBERED_RUN_KEY + projectId, runId)
  } catch {
    // Storage refused (private window, quota): the page still follows the run while it is open.
  }
}

export function forgetImportRun(projectId: string): void {
  try {
    window.localStorage.removeItem(REMEMBERED_RUN_KEY + projectId)
  } catch {
    // Nothing to forget where nothing could be kept.
  }
}
