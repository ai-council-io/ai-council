import { useMemo } from 'react'
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { KnowledgeWriteReceipt } from '../lib/write-receipt'
import type {
  KnowledgeCreateInput,
  KnowledgeDetail,
  KnowledgeItem,
  KnowledgeListResponse,
  KnowledgeRevalidateResponse,
  KnowledgeSeedResponse,
  KnowledgeSeedRunsResponse,
  KnowledgeUpdateInput,
} from '@/types/api'

/** The orders graph-service applies (`KNOWLEDGE_SORT_KEYS`), the fqn always the last key. */
export type KnowledgeSortField = 'updated_at' | 'created_at' | 'title' | 'type'

/**
 * How many entries the Knowledge page asks for at a time (ADR-203).
 *
 * The page used to ask for the whole base and keep every entry in the DOM: on keycloak (3 251
 * listed entries, 2026-10-12) that was 3.36 MB over 2.3 s, then ~1.1 s of frozen renderer per
 * keystroke in the search box and ~3.5 s per click on an entry. A page of a fixed size makes the
 * browser's work independent of the base's size; the rest arrives on "Show more".
 */
export const KNOWLEDGE_PAGE_SIZE = 100

/** One question the listing is asked. Every field is part of the answer's cache identity. */
export interface KnowledgeListQuery {
  typeFilter?: string | null
  includeDeleted?: boolean
  /** Empty = a reader without a branch, served the default-branch view. */
  branch?: string
  /** The machine-written layer nobody has reviewed (AM-6.1). */
  includeDrafts?: boolean
  /**
   * The search, answered by graph-service over titles — spelling variants (`k8s` reaches
   * `kubernetes`), one required position per word (AF-30) — and over tags by substring.
   *
   * Passed through, never interpreted here: a second implementation of the expansion in a second
   * service would be free to describe a different question than the one answered.
   */
  search?: string
  /** Only the caller's OWN Draft Mode drafts (ADR-167) — not the same thing as `includeDrafts`. */
  onlyMyDrafts?: boolean
  /**
   * Only entries whose writer's branch was not measured (HK-D25 rule 8). Asks for the held layer with
   * them, as the agent's `list_knowledge(line_unmeasured=True)` does: a hold is part of "not measured".
   */
  onlyLineUnmeasured?: boolean
  sortBy?: KnowledgeSortField
  sortDesc?: boolean
}

function listingParams(
  q: KnowledgeListQuery, limit: number, offset: number,
): Record<string, string> {
  const params: Record<string, string> = { limit: String(limit) }
  if (offset > 0) params.offset = String(offset)
  if (q.typeFilter) params.type = q.typeFilter
  if (q.includeDeleted) params.include_deleted = 'true'
  if (q.branch) params.branch = q.branch
  if (q.includeDrafts) params.include_drafts = 'true'
  if (q.search) {
    params.name_match = q.search
    params.match_tags = 'true'
  }
  if (q.onlyMyDrafts) params.only_my_drafts = 'true'
  if (q.onlyLineUnmeasured) {
    params.only_line_unmeasured = 'true'
    params.include_held = 'true'
  }
  if (q.sortBy) {
    params.sort_by = q.sortBy
    params.sort_desc = q.sortDesc === false ? 'false' : 'true'
  }
  return params
}

/** The question's identity, field by field: two questions never share a cache slot. */
function listingKey(q: KnowledgeListQuery) {
  return [
    q.typeFilter ?? null, q.includeDeleted ?? false, q.branch ?? '', q.includeDrafts ?? false,
    q.search ?? '', q.onlyMyDrafts ?? false, q.sortBy ?? '', q.sortDesc ?? true, q.onlyLineUnmeasured ?? false,
  ]
}

async function fetchListing(
  projectId: string | undefined, q: KnowledgeListQuery, limit: number, offset: number,
): Promise<KnowledgeListResponse> {
  const resp = await apiClient.get<KnowledgeListResponse>(`/projects/${projectId}/knowledge`, {
    params: listingParams(q, limit, offset),
  })
  return resp.data
}

const NO_ENTRIES: KnowledgeItem[] = []

/**
 * The listing, one page of `KNOWLEDGE_PAGE_SIZE` at a time, in the server's order (ADR-203).
 *
 * `first` is the first page's envelope — the total, the base size, the type counts and every
 * explanation of a search — which the server computes over the whole filter, never over the page.
 * `entries` is every page loaded so far, an entry that moved between two requests shown once.
 */
export function useKnowledgePages(projectId: string | undefined, q: KnowledgeListQuery) {
  const query = useInfiniteQuery({
    // `['knowledge', projectId]` first, so every mutation's invalidation reaches it.
    queryKey: ['knowledge', projectId, 'pages', ...listingKey(q)],
    queryFn: ({ pageParam }) => fetchListing(projectId, q, KNOWLEDGE_PAGE_SIZE, pageParam),
    initialPageParam: 0,
    // A new search keeps the last answer on screen until its own lands: without it the new key
    // has no data, the page drops to a full-page spinner and unmounts the very box being typed
    // into (seen in Chrome, 2026-10-13).
    // Another project's answer is never a placeholder for this one's.
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey[1] === projectId ? keepPreviousData(previous) : undefined,
    // The next page starts where the loaded rows end — counted, not assumed to be full pages.
    getNextPageParam: (last, pages) =>
      last.has_more ? pages.reduce((n, page) => n + page.entries.length, 0) : undefined,
    enabled: !!projectId,
    staleTime: 30_000,
  })
  const pages = query.data?.pages
  const entries = useMemo(() => collectEntries(pages), [pages])
  return {
    first: pages?.[0],
    firstPageError: pages ? null : query.error,
    retry: query.refetch,
    entries,
    isLoading: query.isLoading,
    /** The rows shown belong to the previous search; the new answer is on its way. */
    isRefreshing: query.isPlaceholderData,
    hasMore: query.hasNextPage,
    isLoadingMore: query.isFetchingNextPage,
    loadMore: query.fetchNextPage,
  }
}

function collectEntries(pages: KnowledgeListResponse[] | undefined): KnowledgeItem[] {
  if (!pages) return NO_ENTRIES
  const seen = new Set<string>()
  const entries: KnowledgeItem[] = []
  for (const page of pages) {
    for (const entry of page.entries) {
      if (seen.has(entry.fqn)) continue
      seen.add(entry.fqn)
      entries.push(entry)
    }
  }
  return entries
}

/**
 * The size of a listing without its rows: one entry is asked for, and the envelope's `total`,
 * `base_total` and `by_type` are counted by the server over the whole filter (ADR-203). For a
 * caller that shows counts — the project dashboard, the drafts toggle — not entries.
 */
export function useKnowledgeSummary(projectId: string | undefined, q: KnowledgeListQuery = {}) {
  return useQuery({
    queryKey: ['knowledge', projectId, 'summary', ...listingKey(q)],
    queryFn: () => fetchListing(projectId, q, 1, 0),
    enabled: !!projectId,
    staleTime: 30_000,
  })
}

/**
 * Every branch, as the server spells it (`ai_council_shared.branch_vocabulary.BRANCH_ALL`): a
 * reader who asks for "*" is served the wide view rather than one line of work.
 */
export const EVERY_BRANCH = '*'

/**
 * How many Draft Mode drafts the caller has in this project, on EVERY branch.
 *
 * Every branch because a draft lives on whichever branch it was written from — an agent in
 * Claude Code writes where its working tree stands — and the page opens on the default one. On
 * 2026-09-25 a person's six fresh drafts were on a feature branch, invisible from where the page
 * was reading, with nothing on screen saying they existed.
 */
export function useMyDrafts(projectId: string | undefined) {
  return useKnowledgeSummary(projectId, { branch: EVERY_BRANCH, onlyMyDrafts: true })
}

/**
 * One entry, read from the line the page writes from (`WriterLine`): its branch decides which text of the entry
 * comes back (ADR-233 — the entry's own, or a branch's revision), whether another branch's text conflicts with it,
 * and which review position rides with it. It is the line an edit is then judged from, so the `content_hash` the
 * edit sends back is the one that line read. Read without it, the page would show the entry's own text while the
 * branch reads a revision.
 */
export function useKnowledgeDetail(projectId: string | undefined, fqn: string | null, line: WriterLine = NO_LINE) {
  return useQuery({
    queryKey: ['knowledge-detail', projectId, fqn, line.branch],
    queryFn: async () => {
      const encoded = encodeURIComponent(fqn!)
      const resp = await apiClient.get<KnowledgeDetail>(
        `/projects/${projectId}/knowledge/${encoded}`,
        { params: writerParams(line) },
      )
      return resp.data
    },
    enabled: !!projectId && !!fqn,
    staleTime: 30_000,
  })
}

/**
 * The line a write comes from (BR-1.4): the branch the page reads, stated in the query parameter a
 * read states it in. A person has no working tree, so the page's branch picker is the line; an
 * agent's is measured from its tree. graph-service refuses a write by an existing entry this line
 * does not see (BR-1.2). Empty is a writer without a line, judged from the default branch — the
 * view the page shows when no branch is picked. Never "every branch": nobody writes from there.
 */
export interface WriterLine {
  branch: string
}

export const NO_LINE: WriterLine = { branch: '' }

function writerParams(line: WriterLine): Record<string, string> {
  return line.branch ? { branch: line.branch } : {}
}

export function useCreateKnowledge(projectId: string | undefined, line: WriterLine = NO_LINE) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (data: KnowledgeCreateInput) => {
      const resp = await apiClient.post<KnowledgeWriteReceipt>(`/projects/${projectId}/knowledge`, data, {
        params: writerParams(line),
      })
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['knowledge', projectId] })
    },
  })
}

export function useUpdateKnowledge(projectId: string | undefined, line: WriterLine = NO_LINE) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ fqn, data }: { fqn: string; data: KnowledgeUpdateInput }) => {
      const encoded = encodeURIComponent(fqn)
      const resp = await apiClient.put(`/projects/${projectId}/knowledge/${encoded}`, data, {
        params: writerParams(line),
      })
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['knowledge', projectId] })
      qc.invalidateQueries({ queryKey: ['knowledge-detail', projectId] })
    },
  })
}

/** What a delete did. A refusal (no such entry, another user's draft, removed meanwhile) arrives as
 *  an HTTP status, never as this body; a repeat delete is `already_deleted`, not a change. */
export interface KnowledgeDeleteResult {
  fqn: string
  deleted: boolean
  already_deleted?: boolean
  deleted_at?: string
  title?: string
}

/** What a restore did — `already_live` when there was nothing to restore. */
export interface KnowledgeRestoreResult {
  fqn: string
  restored: boolean
  already_live?: boolean
  title?: string
}

export function useDeleteKnowledge(projectId: string | undefined, line: WriterLine = NO_LINE) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (fqn: string): Promise<KnowledgeDeleteResult> => {
      const encoded = encodeURIComponent(fqn)
      const resp = await apiClient.delete<KnowledgeDeleteResult>(`/projects/${projectId}/knowledge/${encoded}`, {
        params: writerParams(line),
      })
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['knowledge', projectId] })
    },
  })
}

export function useRestoreKnowledge(projectId: string | undefined, line: WriterLine = NO_LINE) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (fqn: string): Promise<KnowledgeRestoreResult> => {
      const encoded = encodeURIComponent(fqn)
      const resp = await apiClient.post<KnowledgeRestoreResult>(
        `/projects/${projectId}/knowledge/${encoded}/restore`,
        undefined,
        { params: writerParams(line) },
      )
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['knowledge', projectId] })
    },
  })
}

/**
 * Re-check every diagram-bearing entry (ADR-054): repairs what is repairable and
 * reports what is not. Catches up entries written before validation existed, and
 * any stored while the validator was unreachable.
 */
export function useRevalidateKnowledge(projectId: string | undefined) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async () => {
      const resp = await apiClient.post<KnowledgeRevalidateResponse>(
        `/projects/${projectId}/knowledge/revalidate`,
        {},
      )
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['knowledge', projectId] })
      qc.invalidateQueries({ queryKey: ['knowledge-detail', projectId] })
    },
  })
}

export function useApproveKnowledge(projectId: string | undefined, line: WriterLine = NO_LINE) {
  const qc = useQueryClient()
  return useMutation<unknown, Error, string>({
    mutationFn: async (fqn: string) => {
      const resp = await apiClient.post(
        `/projects/${projectId}/knowledge/${encodeURIComponent(fqn)}/approve`,
        undefined,
        { params: writerParams(line) },
      )
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['knowledge', projectId] })
    },
  })
}

/**
 * Fill the base from the repositories' merge-request history (AM-11.3).
 *
 * Safe to press twice: one merge request holds at most one draft slot, so a
 * re-run writes nothing new. That is why there is no confirmation step.
 */
export function useSeedKnowledge(projectId: string | undefined) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async () => {
      const resp = await apiClient.post<KnowledgeSeedResponse>(
        `/projects/${projectId}/knowledge/seed`,
      )
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['knowledge-seed-runs', projectId] })
    },
  })
}

/** The seed journal: one row per repository per attempt, newest first. */
export function useKnowledgeSeedRuns(projectId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: ['knowledge-seed-runs', projectId],
    queryFn: async () => {
      const resp = await apiClient.get<KnowledgeSeedRunsResponse>(
        `/projects/${projectId}/knowledge/seed-runs`,
        { params: { limit: 20 } },
      )
      return resp.data
    },
    enabled: !!projectId && enabled,
    staleTime: 15_000,
  })
}
