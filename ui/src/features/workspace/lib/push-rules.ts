import type { PushTaskResponse } from '@/types/api'

/** One repository whose branch rules the forge did not show this connection, in the forge's words. */
export interface UnreadRules {
  /** The repository's name on a multi-repository push; empty for a single repository. */
  repo: string
  because: string
}

/**
 * The repositories a push went to without Council reading their branch rules: the forge kept them
 * from this connection (Bitbucket without repository admin, ADR-213) and applied them itself when
 * the push arrived. A multi-repository push names each repository; a single one has no name to give.
 */
export function rulesUnread(result: PushTaskResponse | undefined): UnreadRules[] {
  if (!result) return []
  const repos = result.repos ?? []
  if (repos.length > 0) {
    return repos
      .filter((r) => r.protection_unreadable_because)
      .map((r) => ({ repo: r.repo, because: r.protection_unreadable_because ?? '' }))
  }
  const because = result.protection_unreadable_because ?? ''
  return because ? [{ repo: '', because }] : []
}
