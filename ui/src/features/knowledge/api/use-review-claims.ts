import { useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'

import { apiClient } from '@/lib/api-client'
import type { ReviewClaim } from '@/types/api'

/** graph-service's answer through the gateway (`POST …/knowledge-claims`, KR-47). */
export interface ReviewClaimsPage {
  /** Each seen entry that holds a position on the reader's line — the listing's `claim`, by fqn. */
  claims: Record<string, ReviewClaim>
  /** How many of the named entries the caller may see. */
  visible: number
}

export interface ReviewClaimsRead {
  /** The claims read so far; empty while the read is in flight or when it failed. */
  claims: Record<string, ReviewClaim>
  /** The read failed: the screen must say the marks are unread, never draw it as "no marks". */
  unread: boolean
}

const NO_CLAIMS: Record<string, ReviewClaim> = {}

/**
 * Review's marks for the entries a screen names by title, read in ONE request for the whole screen
 * (KR-47): "Most-read knowledge", "Requirements" and a ticket's distilled note get their titles from
 * answers that know nothing of review, and draw the listing's badges from these claims.
 *
 * What it does not do: read anything but the claim (no history, no uncommitted-work notice); ask
 * anything while `enabled` is false or no address is named; tell a failed read from "no marks" by
 * itself — `unread` says so, and the screen prints it. The line is the Knowledge page's: `branch`
 * empty reads the default view.
 */
export function useReviewClaims(
  projectId: string,
  fqns: readonly string[],
  { branch = '', enabled = true }: { branch?: string; enabled?: boolean } = {},
): ReviewClaimsRead {
  const asked = useMemo(() => [...new Set(fqns.filter(Boolean))].sort(), [fqns])
  const query = useQuery({
    queryKey: ['review-claims', projectId, branch, asked],
    queryFn: async () => {
      const resp = await apiClient.post<ReviewClaimsPage>(`/projects/${projectId}/knowledge-claims`, {
        branch,
        entry_fqns: asked,
      })
      return resp.data
    },
    enabled: enabled && Boolean(projectId) && asked.length > 0,
  })
  return { claims: query.data?.claims ?? NO_CLAIMS, unread: query.isError }
}
