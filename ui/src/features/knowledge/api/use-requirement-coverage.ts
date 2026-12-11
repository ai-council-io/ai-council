import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/** A test naming a requirement: its file, its name ("<module>" for a module's mark), the mark's line. */
export interface RequirementTest {
  path: string
  test: string
  line: number
}

export interface RequirementEntryRef {
  fqn: string
  title: string
  /** An item's status — open | done | withdrawn | unstated (KC-2.23); "" on a duplicate's entries. */
  status: string
}

export type RequirementStatus =
  | 'implemented'
  | 'partially-implemented'
  | 'not-implemented'
  | 'withdrawn'
  | 'unstated'

export interface RequirementCoverageRow {
  /** The number the title starts with: R-KR-45. */
  id: string
  fqn: string
  title: string
  status: RequirementStatus | string
  tests: RequirementTest[]
  /** The tracker items whose «Requirements:» / «Требования:» line names the number. */
  items: RequirementEntryRef[]
}

export interface RequirementUnknownReference {
  id: string
  path: string
  test: string
  line: number
}

export interface RequirementDuplicate {
  id: string
  entries: RequirementEntryRef[]
}

/**
 * GET /projects/{id}/requirements/coverage (KC-2.13, R-KR-45) — graph-service's report, field for
 * field. The five break lists are decided there; this page shows them and decides nothing.
 */
export interface RequirementCoverageReport {
  requirements: RequirementCoverageRow[]
  unknown_references: RequirementUnknownReference[]
  duplicates: RequirementDuplicate[]
  untested: string[]
  unnamed: string[]
  /** Not built whole, and only done or withdrawn items name it — nobody will close it (KC-2.23). */
  no_open_item: string[]
  /** Items naming a requirement whose status tag says neither open nor closed. */
  items_without_status: RequirementEntryRef[]
  /** Marked not-implemented and tested — the status probably lags; listed, not a break. */
  tested_but_not_implemented: string[]
  /** Files whose marks could not be read — said, never counted as "no marks". */
  unreadable_files: string[]
  /**
   * Why `untested` could not be decided — files a mark can live in that were never read, or could
   * not be — and "" when it was. Non-empty means `untested` is empty because nothing is known.
   */
  untested_unknown: string
  /** Why the report is empty, when it is: "no requirements". */
  reason: string
  items_read: number
}

export function useRequirementCoverage(projectId: string | undefined) {
  return useQuery({
    queryKey: ['requirement-coverage', projectId],
    queryFn: async () => {
      const resp = await apiClient.get<RequirementCoverageReport>(
        `/projects/${projectId}/requirements/coverage`,
      )
      return resp.data
    },
    enabled: Boolean(projectId),
  })
}
