import { useMutation, useQueryClient } from '@tanstack/react-query'

import { apiClient } from '@/lib/api-client'
import {
  knowledgeImportRunKey,
  type KnowledgeImportRun,
} from '@/features/transfer/api/use-knowledge-import-run'

/**
 * Knowledge bundle import (counterpart to use-export-knowledge) — STARTS the import (ADR-215).
 *
 * Reads the chosen file as text and POSTs the raw bytes to the api-gateway import endpoint. The
 * answer is the run rag-service started (202), not what the import did: that is read back by
 * `useKnowledgeImportRun`, because an import grows with the bundle and outlived every request
 * timeout on the way. A file that is not a bundle is refused here, before any run exists, with the
 * parser's reason.
 *
 * Import is a merge keyed on each entry's source FQN AND its body hash: re-running the same file
 * updates the same nodes in place rather than duplicating them, and an entry that has not changed
 * at all is reported as unchanged with nothing written.
 */
export function useImportKnowledge(projectId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (file: File): Promise<KnowledgeImportRun> => {
      const body = await file.text()
      const response = await apiClient.post<KnowledgeImportRun>(
        `/projects/${projectId}/import-knowledge`,
        body,
        { headers: { 'Content-Type': 'application/json' } },
      )
      return response.data
    },
    onSuccess: (run) => {
      // The start's own answer is the run's first reading: show it before the first poll.
      if (run.run_id) qc.setQueryData(knowledgeImportRunKey(projectId, run.run_id), run)
    },
  })
}
