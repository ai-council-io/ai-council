/** A finding reported by an external analyzer or review (ADR-040, ADR-162). */
export interface FindingItem {
  source: string
  revision?: string | null
  analyzed_at?: string | null
  /** Whether the scan matches the native analysis of this finding's repository and line. */
  current?: boolean | null
  rule_id: string | null
  rule_name: string | null
  severity: string
  category: string | null
  message: string | null
  file_path: string | null
  line: number | null
  /** The reviewer's name for a model finding (ADR-160); empty for every other source. */
  title?: string
  /**
   * Where the row came from on a branch read (ADR-162): `branch` is the branch's
   * overlay — where review findings live; `base` means the branch was not asked
   * about it, never "still true on the branch". Absent means the base.
   */
  origin?: 'base' | 'branch'
}

export interface FindingsResponse {
  findings: FindingItem[]
  total: number
  by_source: Record<string, number>
  by_severity: Record<string, number>
}
