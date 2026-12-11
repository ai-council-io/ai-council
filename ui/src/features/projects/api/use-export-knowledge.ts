import { useMutation } from '@tanstack/react-query'

import { apiClient } from '@/lib/api-client'
import { filenameFromDisposition, saveBlob } from '@/lib/download'

/**
 * Knowledge export download (T12.3, P12.3).
 *
 * Browser anchor `<a download href=…>` can't send the Authorization
 * header, so we fetch via apiClient (which carries the JWT) with
 * `responseType: blob` and trigger a synthetic anchor click to save.
 *
 * The api-gateway endpoint sets `Content-Disposition: attachment;
 * filename="..."` (T12.1); we parse it for the suggested filename so
 * the file lands in the operator's Downloads folder with a sensible
 * name. Counters echo in `X-AI-Council-*` headers so the success
 * toast can summarise without re-parsing the bundle.
 */

interface ExportResult {
  /** Server-suggested filename (already triggered the save). */
  filename: string
  conventionCount: number
  knowledgeCount: number
  byteSize: number
  /**
   * What the export policy deliberately left out, per reason.
   *
   * A portable bundle omits deleted entries and knowledge that lives only on
   * branch work which has not landed. Saying only what was kept would let the
   * operator read the bundle as a complete copy of the project — so the counts
   * of what was withheld travel with the counts of what was not.
   */
  withheld: Array<{ reason: string; count: number }>
  /** Whether the bundle carries other users' private drafts. */
  allDrafts: boolean
}

/** `reason=count,reason=count` as the gateway writes it. */
function parseWithheld(
  header: string | undefined,
): Array<{ reason: string; count: number }> {
  if (!header) return []
  return header
    .split(',')
    .map((part) => part.split('='))
    .filter((pair) => pair.length === 2 && pair[0] !== '')
    .map(([reason, count]) => ({ reason, count: Number(count) }))
    .filter((entry) => Number.isFinite(entry.count) && entry.count > 0)
}

export interface ExportRequest {
  projectId: string
  /**
   * Include other users' private drafts (AF-123). Off unless the operator
   * ticked it: a bundle normally carries the caller's own drafts and nobody
   * else's, and the gateway refuses this with 403 without the
   * `knowledge:export_drafts` permission.
   */
  includeAllDrafts?: boolean
}

export function useExportKnowledge() {
  return useMutation({
    mutationFn: async ({
      projectId,
      includeAllDrafts = false,
    }: ExportRequest): Promise<ExportResult> => {
      const response = await apiClient.get(
        `/projects/${projectId}/export-knowledge`,
        {
          responseType: 'blob',
          params: includeAllDrafts ? { include_all_drafts: true } : undefined,
        },
      )
      const blob = response.data as Blob
      const filename = filenameFromDisposition(
        response.headers['content-disposition'] as string | undefined,
        'ai-council-knowledge.json',
      )
      saveBlob(blob, filename)
      return {
        filename,
        conventionCount: Number(
          response.headers['x-ai-council-convention-count'] ?? 0,
        ),
        knowledgeCount: Number(
          response.headers['x-ai-council-knowledge-count'] ?? 0,
        ),
        byteSize: blob.size,
        withheld: parseWithheld(
          response.headers['x-ai-council-withheld'] as string | undefined,
        ),
        // What the SERVER did, not what the checkbox said. The two agree today;
        // reading the answer keeps the toast honest if a gateway ever declines
        // the wider form without failing the request.
        allDrafts: response.headers['x-ai-council-all-drafts'] === 'true',
      }
    },
  })
}
