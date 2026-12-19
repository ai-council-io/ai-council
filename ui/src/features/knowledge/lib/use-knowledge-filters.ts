import { useState } from 'react'
import { EVERY_BRANCH, type KnowledgeSortField, type WriterLine } from '../api/use-knowledge'

export type SortDirection = 'asc' | 'desc'

export const SORT_OPTIONS: ReadonlyArray<{
  value: KnowledgeSortField
  label: string
  defaultDir: SortDirection
}> = [
  { value: 'updated_at', label: 'Last updated', defaultDir: 'desc' },
  { value: 'created_at', label: 'Created', defaultDir: 'desc' },
  { value: 'title', label: 'Title', defaultDir: 'asc' },
  { value: 'type', label: 'Type', defaultDir: 'asc' },
]

/** Which kind of draft the listing shows — two different kinds, one listing at a time. */
type Drafts = 'none' | 'unreviewed' | 'mine'

/** What narrows the Knowledge page's listing: read by the page's query and by its header. */
export interface KnowledgeFilters {
  typeFilter: string | null
  setTypeFilter: (type: string | null) => void
  sortField: KnowledgeSortField
  sortDirection: SortDirection
  /** The field picked again flips its direction; another field starts at its own default. */
  chooseSort: (field: KnowledgeSortField) => void
  showDeleted: boolean
  toggleDeleted: () => void
  /** Machine-written entries nobody has reviewed (AM-6.1) — excluded at the server's query. */
  showDrafts: boolean
  toggleDrafts: () => void
  /** The viewer's OWN Draft Mode drafts, read from every branch (ADR-167). */
  showMyDrafts: boolean
  toggleMyDrafts: () => void
  /**
   * Only entries whose writer's branch was not measured, the held ones with them (HK-D25 rule 8) — the
   * set Council made visible to the whole project rather than to one branch, findable as the rule asks.
   */
  showUnmeasured: boolean
  toggleUnmeasured: () => void
  /** Empty = no branch named: the server answers with the default-branch view. */
  branch: string
  setBranch: (branch: string) => void
}

export function useKnowledgeFilters(): KnowledgeFilters {
  const [typeFilter, setTypeFilter] = useState<string | null>(null)
  const [sort, setSort] = useState({ field: 'updated_at' as KnowledgeSortField, direction: 'desc' as SortDirection })
  const [showDeleted, setShowDeleted] = useState(false)
  const [drafts, setDrafts] = useState<Drafts>('none')
  const [branch, setBranch] = useState('')
  const [showUnmeasured, setShowUnmeasured] = useState(false)
  const flip = (kind: Drafts) => setDrafts((now) => (now === kind ? 'none' : kind))
  return {
    typeFilter,
    setTypeFilter,
    sortField: sort.field,
    sortDirection: sort.direction,
    chooseSort: (field) => setSort((now) => nextSort(now, field)),
    showDeleted,
    toggleDeleted: () => setShowDeleted((now) => !now),
    showDrafts: drafts === 'unreviewed',
    toggleDrafts: () => flip('unreviewed'),
    showMyDrafts: drafts === 'mine',
    toggleMyDrafts: () => flip('mine'),
    showUnmeasured,
    toggleUnmeasured: () => setShowUnmeasured((now) => !now),
    branch,
    setBranch,
  }
}

function nextSort(
  now: { field: KnowledgeSortField; direction: SortDirection },
  field: KnowledgeSortField,
): { field: KnowledgeSortField; direction: SortDirection } {
  if (now.field === field) return { field, direction: now.direction === 'asc' ? 'desc' : 'asc' }
  return { field, direction: SORT_OPTIONS.find((o) => o.value === field)?.defaultDir ?? 'desc' }
}

/**
 * The line the listing is read on — and every panel beside it that draws review's marks (KR-47): "my
 * drafts" reads every branch, where a draft lives wherever it was written; otherwise the branch the
 * picker names, empty for the default view.
 */
export function listingBranch(filters: Pick<KnowledgeFilters, 'branch' | 'showMyDrafts'>): string {
  return filters.showMyDrafts ? EVERY_BRANCH : filters.branch
}

/**
 * The line the page writes from (BR-1.4): the branch the picker names, empty for the default view.
 * Not `listingBranch`: "my drafts" READS every branch, but a write comes from one line, and
 * graph-service refuses "every branch" as a writer. While "my drafts" is on the picker is hidden and
 * keeps its value — a draft on another branch is refused with a sentence naming that branch.
 */
export function writerLine(filters: Pick<KnowledgeFilters, 'branch'>): WriterLine {
  return { branch: filters.branch }
}

/**
 * How many narrowings stand behind the folded "Filters" button: a filter that is
 * on but out of sight leaves a short or empty list with nothing on the screen to explain it.
 *
 * A branch counts when one is named instead of "Default branch" — the page knows that much without
 * asking the server, not whether the named branch happens to be the default. While "my drafts" is
 * on, the branch is not read (every branch is) and is not counted.
 */
export function narrowingCount(filters: KnowledgeFilters, branchHidden = true): number {
  return [
    filters.typeFilter !== null,
    filters.showDrafts,
    filters.showMyDrafts,
    filters.showDeleted,
    filters.showUnmeasured,
    branchHidden && filters.branch !== '' && !filters.showMyDrafts,
  ].filter(Boolean).length
}
