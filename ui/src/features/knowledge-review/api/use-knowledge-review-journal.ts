import { useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * What knowledge review marked in a project (ADR-195 §6, KC-2.7, KC-2.19, KR-32): the journal of
 * applied and undone marks and of the verdicts the project's second opinion did not confirm, and the
 * verdicts not applied on one line (the branch panel beside a code review, R-KR-44).
 *
 * Nothing here applies a verdict: a held verdict is applied by nobody (KR-32), so there is no
 * mutation for it — only Undo, a person's one handle on knowledge review.
 *
 * Every list is paged at the server (`offset`, `has_more`): the journal grows with every verdict,
 * and a feed that silently stops at its first page reads as complete when it is not.
 */

/**
 * What review found about an entry on a line — what a delta saw before or after, or what a reader is
 * shown. Never a restatement of the entry (KC-2.19).
 */
export interface ClaimState {
  /** `code_description` | `decision` | `measurement` — `` for a position a pair task wrote. */
  kind: string
  verified_commit: string
  /** The commit the code was found to diverge at; empty — it does not diverge. */
  diverges_since: string
  /** What the reviewer found the code doing instead. */
  divergence: string
  measured_at: string
  code_committed_at: string
  written_at: string
  archived_at: string
  archive_reason: string
  model: string
  review_run: string
}

export interface Person {
  id: string
  email: string
  name: string
}

/**
 * The reviewer's verdict on one task, as stored (KC-2.19) — read loosely: a verdict of the withdrawn
 * open review has no `form` and none of these answers.
 */
export interface Verdict {
  /** `code` | `pair` — absent on a verdict of the withdrawn open review. */
  form?: string
  entry_fqn?: string
  /** A pair task's other entry. */
  other_entry_fqn?: string
  /** A code task: the entry's kind, and whether it still holds (`yes` | `no` | `not_checkable`). */
  kind?: string
  still_holds?: string
  divergence?: string
  /** A pair task: `replaces` | `replaced_by` | `disputes` | `alongside`. */
  relation?: string
  /** What the code does now, or what differs between the two entries. */
  what?: string
  grounds?: { source?: string; ref?: string; quote?: string }[]
  checked_symbols?: string[]
}

export interface ClaimDelta {
  /** The delta; for a held verdict, its request. */
  fqn: string
  /** `add` | `change` | `retire` | `undo` | `held` — a verdict nothing applied (KR-32). */
  op: string
  entry_fqn: string
  entry_title: string
  line_fqn: string
  repo_id: string
  branch: string
  claim_fqn: string
  /** Null — no position before (an add). */
  before: ClaimState | null
  /** Null — no position after (an undone add). */
  after: ClaimState | null
  verdict: Verdict
  request_fqn: string
  applied_at: string
  /** Null — the applier, on its own. */
  applied_by: Person | null
  /** This row undoes that one. */
  undoes: string
  /** Set when this row was undone, and by which row. */
  undone_at: string
  undone_by: string
  /** Which tier answered the verdict this row applied — 'short' | 'agent'; '' says nothing. */
  tier: string
  /** Why a held row's verdict was not applied — the second opinion's words; empty on every other row. */
  held_because: string[]
}

export interface ClaimDeltaPage {
  deltas: ClaimDelta[]
  total: number
  has_more: boolean
  offset: number
}

export interface Proposal {
  request_fqn: string
  entry_fqn: string
  entry_title: string
  line_fqn: string
  repo_id: string
  branch: string
  verdict: Verdict
  answered_at: string
  model: string
  confirmed_by: string[]
  checked_sha: string
  /** `held` | `undone` | `` — not judged yet. A row from before KR-32 may say `proposed`: it is held. */
  application: string
  /** Why it is held: its second opinion did not confirm it. Nobody applies it. */
  held_because: string[]
  /** `code` | `pair`, and a pair's other entry. */
  task: string
  other_entry_fqn: string
  other_entry_title: string
  /**
   * Which tier of the run answered it (KR-8): `short` — one model with no tools over the material
   * the review assembled; `agent` — the model in the checkout with the read-only tools. Empty for
   * a verdict answered before the field existed, and then nothing is said about it.
   */
  tier: string
}

export interface ProposalPage {
  proposals: Proposal[]
  total: number
  has_more: boolean
  offset: number
}

export interface JournalFilter {
  entryFqn?: string
  repoId?: string
  branch?: string
}

const PAGE = 50

const base = (projectId: string) => `/projects/${projectId}/knowledge-review`

/** Every key under it is re-read after an undo. */
export const knowledgeReviewKey = (projectId: string | undefined) => ['knowledge-review', projectId] as const

function lineParams(filter: JournalFilter): Record<string, string> {
  const params: Record<string, string> = {}
  if (filter.entryFqn) params.entry_fqn = filter.entryFqn
  if (filter.repoId && filter.branch) {
    params.repo_id = filter.repoId
    params.branch = filter.branch
  }
  return params
}

export function useClaimJournal(projectId: string | undefined, filter: JournalFilter = {}) {
  return useInfiniteQuery({
    queryKey: [...knowledgeReviewKey(projectId), 'journal', filter],
    queryFn: async ({ pageParam }) => {
      const { data } = await apiClient.get<ClaimDeltaPage>(`${base(projectId ?? '')}/journal`, {
        params: { ...lineParams(filter), offset: pageParam, limit: PAGE },
      })
      return data
    },
    initialPageParam: 0,
    getNextPageParam: (last) => (last.has_more ? last.offset + last.deltas.length : undefined),
    enabled: !!projectId,
    staleTime: 15_000,
  })
}

export function useProposals(projectId: string | undefined, filter: JournalFilter = {}) {
  return useInfiniteQuery({
    queryKey: [...knowledgeReviewKey(projectId), 'proposals', filter],
    queryFn: async ({ pageParam }) => {
      const { data } = await apiClient.get<ProposalPage>(`${base(projectId ?? '')}/proposals`, {
        params: { ...lineParams(filter), offset: pageParam, limit: PAGE },
      })
      return data
    },
    initialPageParam: 0,
    getNextPageParam: (last) => (last.has_more ? last.offset + last.proposals.length : undefined),
    enabled: !!projectId,
    staleTime: 15_000,
  })
}

/** Undo one applied delta; a refusal (409) carries `{refused, reason}` — what to undo first. */
export function useUndoDelta(projectId: string | undefined) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (deltaFqn: string) => {
      const { data } = await apiClient.post<{ undone_by: string }>(`${base(projectId ?? '')}/journal/undo`, {
        delta_fqn: deltaFqn,
      })
      return data
    },
    retry: false,
    onSettled: () => queryClient.invalidateQueries({ queryKey: knowledgeReviewKey(projectId) }),
  })
}
