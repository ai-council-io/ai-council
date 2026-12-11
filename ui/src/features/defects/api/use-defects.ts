import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { KnowledgeDetail } from '@/types/api'
import { extractApiError } from '@/lib/api-errors'
import type { ComponentVocabulary, VocabularyUnread } from '../lib/component-vocabulary'
import type { FixCommitsAnswer, FixCommitsUnread } from '../lib/fix-commits'
import {
  composeStatusWrite,
  readRegister,
  todayIso,
  type DefectCounts,
  type DefectRegisterAnswer,
  type StatusChange,
} from '../lib/defect-register'

/**
 * Every entry tagged `defect` the page's line sees, counted (ADR-234, decision 11).
 *
 * graph-service's narrow read of the register (`GET …/defects?rows=true`, DF-7.7) — the read
 * `list_defects` makes: every row, with none of the enrichment the knowledge listing carries to each
 * entry. Every row because the counts are the point: a page of a hundred would count a hundred.
 * `branch` is the line, as on the Knowledge page; empty is the default-branch view.
 *
 * The key starts with `['knowledge', projectId]`, so every write on the Knowledge page refreshes it.
 */
export function useDefectRegister(projectId: string | undefined, branch: string) {
  return useQuery({
    queryKey: ['knowledge', projectId, 'defects', branch],
    queryFn: async () => {
      const params: Record<string, string> = { rows: 'true' }
      if (branch) params.branch = branch
      const resp = await apiClient.get<DefectRegisterAnswer>(`/projects/${projectId}/defects`, { params })
      return readRegister(resp.data.rows ?? [])
    },
    enabled: !!projectId,
    staleTime: 30_000,
  })
}

/**
 * The register's counts alone, from the default-branch view — graph-service's count, no rows on the wire
 * (DF-7.7). The project tile reads this; it used to pay for the whole enriched listing to draw five numbers.
 */
export function useDefectCounts(projectId: string | undefined) {
  return useQuery({
    queryKey: ['knowledge', projectId, 'defect-counts'],
    queryFn: async (): Promise<DefectCounts> => {
      const resp = await apiClient.get<DefectRegisterAnswer>(`/projects/${projectId}/defects`)
      return resp.data.counts
    },
    enabled: !!projectId,
    staleTime: 30_000,
  })
}

/**
 * The names a defect's component may use without being called foreign (DF-7.3): graph-service's
 * vocabulary for the project — its architecture groups and the top directory of each file.
 *
 * A failed read resolves to its cause rather than failing the query: the register is still shown, and
 * the line says the vocabulary was not read instead of counting nothing as foreign. The vocabulary
 * comes from the analysed graph, not from a branch, so the key carries no branch.
 */
export function useComponentVocabulary(projectId: string | undefined) {
  return useQuery({
    queryKey: ['component-vocabulary', projectId],
    queryFn: async (): Promise<ComponentVocabulary | VocabularyUnread> => {
      try {
        const resp = await apiClient.get<ComponentVocabulary>(`/projects/${projectId}/components`)
        return resp.data
      } catch (err) {
        return { unread: extractApiError(err, 'the request failed') }
      }
    },
    enabled: !!projectId,
    staleTime: 300_000,
  })
}

/**
 * Which commits on the page's branch say they fix one of `ids` — the open and in-progress defects (DF-7.5).
 *
 * Computed by the orchestrator from git on every read, the same answer `list_defects` prints. Asked only
 * when a defect is open. A failed read resolves to its cause, so the register is still shown and the
 * line says the search did not run instead of "no commit". The key starts with `['knowledge', projectId]`:
 * a status moved on the page changes which defects are asked about.
 */
export function useFixCommits(projectId: string | undefined, branch: string, ids: readonly string[]) {
  return useQuery({
    queryKey: ['knowledge', projectId, 'defect-fix-commits', branch, ids.join(',')],
    queryFn: async (): Promise<FixCommitsAnswer | FixCommitsUnread> => {
      const params: Record<string, string> = { ids: ids.join(',') }
      if (branch) params.branch = branch
      try {
        const resp = await apiClient.get<FixCommitsAnswer>(`/projects/${projectId}/defects/fix-commits`, { params })
        return resp.data
      } catch (err) {
        return { unread: extractApiError(err, 'the request failed') }
      }
    },
    enabled: !!projectId && ids.length > 0,
    staleTime: 60_000,
  })
}

/** The detail read carries the version it read; the write is sent under it (AF-82). */
interface DefectDetail extends KnowledgeDetail {
  content_hash?: string
}

/**
 * Move one defect's status the way `update_defect` does: read the entry, compose the write from that
 * read (`composeStatusWrite`), send tags and body together under the read's hash — so an edit made in
 * between is refused rather than overwritten — from the page's line. graph-service still judges the
 * tags (DF-3.1); nothing here is a second check of them.
 */
export function useMoveDefect(projectId: string | undefined, branch: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ fqn, change }: { fqn: string; change: StatusChange }) => {
      const url = `/projects/${projectId}/knowledge/${encodeURIComponent(fqn)}`
      const read = await apiClient.get<DefectDetail>(url)
      const body = composeStatusWrite(read.data, change, todayIso(new Date()))
      const resp = await apiClient.put(url, body, { params: branch ? { branch } : {} })
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['knowledge', projectId] })
      qc.invalidateQueries({ queryKey: ['knowledge-detail', projectId] })
    },
  })
}
