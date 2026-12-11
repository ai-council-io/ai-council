import { useMutation, useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import { filenameFromDisposition, saveBlob } from '@/lib/download'

/** The knowledge and conventions of a deleted project, kept as its export bundle (ADR-180). */
export interface ProjectArchive {
  id: string
  project_id: string
  project_name: string
  company_id: string | null
  archived_by: string | null
  /** `delete`: taken before the project was deleted; `orphan`: taken from data left behind. */
  reason: 'delete' | 'orphan'
  archived_at: string | null
  knowledge_entries: number
  conventions: number
  bundle_bytes: number
}

export function useProjectArchives() {
  return useQuery({
    queryKey: ['project-archives'],
    queryFn: async () => {
      const { data } = await apiClient.get<{ archives: ProjectArchive[] }>('/admin/project-archives')
      return data
    },
  })
}

/**
 * Download an archive. It is the export format (ADR-023), so the file imports into any project
 * through the usual import.
 */
export function useDownloadProjectArchive() {
  return useMutation({
    mutationFn: async (archiveId: string) => {
      const response = await apiClient.get(`/admin/project-archives/${archiveId}/download`, {
        responseType: 'blob',
      })
      const filename = filenameFromDisposition(
        response.headers['content-disposition'] as string | undefined,
        'ai-council-knowledge-archive.json',
      )
      saveBlob(response.data as Blob, filename)
      return filename
    },
  })
}
