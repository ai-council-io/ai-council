import { useMutation, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

import { knowledgeImportRunKey, type KnowledgeImportRun } from './use-knowledge-import-run'

/**
 * A selected entry whose rekeyed target FQN holds a FOREIGN node with a
 * DIFFERENT body — the only case the user has to decide.  A same-name entry
 * whose body is byte-identical is not a conflict (there is nothing to
 * overwrite): the server reports it under `identical_source_fqns` and adopts
 * the existing node in place.
 */
export interface CopyConflict {
  source_fqn: string
  kind: string
  source_label: string
  target_fqn: string
  existing_label: string
}

/** Where each selected entry would land in the target — nothing is changed by asking. */
export interface CopySelectionPreview {
  conflicts: CopyConflict[]
  own_copy_source_fqns: string[]
  clean_source_fqns: string[]
  identical_source_fqns: string[]
  /** Source repository → the target's, for every reference to code in the selection. */
  repository_renames: Record<string, string>
  /** Source repositories the target has no match for: their references are left as they are. */
  unmapped_repositories: string[]
}

export interface CopySelectionInput {
  target_project_id: string
  convention_fqns?: string[]
  knowledge_fqns?: string[]
}

export interface CopySelectionRequest extends CopySelectionInput {
  overwrite_source_fqns?: string[]
}

/** Ask where the selection would land in the target: conflicts, own copies, repository names. */
export function useCopyPreview(sourceProjectId: string | undefined) {
  return useMutation({
    mutationFn: async (input: CopySelectionInput) => {
      const resp = await apiClient.post<CopySelectionPreview>(
        `/projects/${sourceProjectId}/copy-selection/preview`,
        input,
      )
      return resp.data
    },
  })
}

/**
 * START copying the selection into the target (ADR-215). The answer is the run, read back from the
 * TARGET project by `useKnowledgeImportRun` — a copy imports entry by entry and used to be cut by
 * the proxy's 60 s while it was still writing. The source project is never changed.
 */
export function useCopySelection(sourceProjectId: string | undefined) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (input: CopySelectionRequest) => {
      const resp = await apiClient.post<KnowledgeImportRun>(
        `/projects/${sourceProjectId}/copy-selection`,
        input,
      )
      return resp.data
    },
    onSuccess: (run, input) => {
      if (run.run_id) qc.setQueryData(knowledgeImportRunKey(input.target_project_id, run.run_id), run)
    },
  })
}
