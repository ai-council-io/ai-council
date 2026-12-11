import { useMutation, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { FindingDismissal } from './use-review-state'

/**
 * Marking a finding "not an issue" on its change, and taking the mark back (ADR-162).
 *
 * Both are the server's word, not the page's: a mark is shown only once the gateway
 * has stored it, and a failure keeps the finding exactly where it was. The server
 * refuses a finding the change's CURRENT review does not raise (404) — a page older
 * than the run that replaced it — so the caller tells the person to reload rather
 * than showing a mark that never landed.
 *
 * Who marks it is the signed-in caller, set by the gateway; nothing here can sign a
 * mark with another name.
 */
function marksUrl(projectId: string, repoId: string, branch: string): string {
  // `encodeURI` keeps the slashes of `feat/x`: the route takes `branch:path`.
  return `/projects/${projectId}/repos/${repoId}/branches/${encodeURI(branch)}/dismissals`
}

/**
 * The review of the change and the queue both count marked findings apart, so both
 * are read again once a mark lands or goes — the card and the panel must agree.
 */
function useRefreshAfterMark(projectId: string, repoId: string, branch: string) {
  const client = useQueryClient()
  return () =>
    Promise.all([
      client.invalidateQueries({ queryKey: ['review-state', projectId, repoId, branch] }),
      client.invalidateQueries({ queryKey: ['review-queue', projectId] }),
    ])
}

export function useMarkNotAnIssue(projectId: string, repoId: string, branch: string) {
  const refresh = useRefreshAfterMark(projectId, repoId, branch)
  return useMutation({
    mutationFn: async (fingerprint: string) => {
      const { data } = await apiClient.post<FindingDismissal>(
        marksUrl(projectId, repoId, branch),
        { fingerprint },
      )
      return data
    },
    onSettled: refresh,
  })
}

export function useRestoreFinding(projectId: string, repoId: string, branch: string) {
  const refresh = useRefreshAfterMark(projectId, repoId, branch)
  return useMutation({
    mutationFn: async (fingerprint: string) => {
      const { data } = await apiClient.delete<{ removed: number }>(
        `${marksUrl(projectId, repoId, branch)}/${encodeURIComponent(fingerprint)}`,
      )
      return data
    },
    onSettled: refresh,
  })
}
