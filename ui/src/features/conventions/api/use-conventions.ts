import axios from 'axios'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { AuthorInfo } from '@/types/api'

export interface BindingCondition {
  type: string
  pattern?: string
  labels?: string[]
  key?: string
  value?: string
  smell_types?: string[]
  pattern_types?: string[]
  direction?: string
}

export interface BindingConditions {
  operator: 'AND' | 'OR'
  conditions: BindingCondition[]
}

export interface ConventionItem {
  fqn: string
  name: string
  description: string
  severity: 'must' | 'should' | 'note'
  category: string
  scope: 'entity' | 'project' | 'path'
  /**
   * Who the rule is written for. `authoring` reaches agents writing code,
   * `review` reaches automatic code review only, `both` reaches each.
   * Optional because a server older than the axis does not send it, and the
   * value it behaves as in that case is `authoring`.
   */
  audience?: 'authoring' | 'review' | 'both'
  enabled: boolean
  authors?: AuthorInfo[]
  bound_count: number
  binding_conditions?: BindingConditions | null
  /** scope='path' only: the paths this rule governs, matched repo-relative. */
  path_globs?: string[]
  bound_entities?: { fqn: string; name: string; node_type: string }[] | null
  is_draft?: boolean
  draft_owner_id?: string
  /** Version of the default rule set that retired this convention. */
  retired_by?: string
  /** FQN of the convention that took over its job. */
  superseded_by_fqn?: string
  /**
   * When an operator deleted this rule. Deleting is reversible — the node keeps
   * its authorship and its bindings — so this is a third state, distinct from
   * `retired_by` (policy switched it off, and switching it back is undone on the
   * next start) and from plain `enabled: false` (just a toggle). They need
   * different words in the UI because they need different actions from the
   * reader.
   */
  deleted_at?: string
  /** User id that deleted it. */
  deleted_by?: string
  /** This rule occupies the slot of one of Council's default conventions. */
  is_default_slot?: boolean
  /**
   * Its text no longer matches that default, so Council will never refresh it
   * again — human wording is not overwritten. Surfaced in the UI because it is
   * otherwise invisible: the admin just sees an old rule and no reason why the
   * default-set update never arrived.
   */
  overrides_default?: boolean
  /**
   * Entity-scope rule with no binding conditions: inert by construction, since
   * binding matches entities against conditions and there are none. Distinct
   * from `bound_count === 0`, which only means "nothing matches yet".
   */
  binds_nothing?: boolean
  /**
   * Why the STORED rule binds by what its scope ignores — the server's own sentence, the one a
   * write with this binding is refused with today (ADR-148). Empty or absent = coherent. Covers
   * more than `binds_nothing`: a project rule still carrying conditions reaches every file, yet
   * its leftover conditions look like an entity binding to anyone reading it.
   */
  contract_issue?: string
  /** What an edit sends back as `expected_content_hash`, so a body that moved is not erased. */
  content_hash?: string
  /**
   * On a create or update answer of a path rule: what its globs name in the analysed project today
   * (ADR-148). Absent on listings — it is computed per write, not stored.
   */
  glob_preview?: GlobPreview
}

/**
 * `matched` of `files_known` analysed files, the first few of them, and the globs that name none
 * (`unmatched_globs`, absent from a server older than defect f98e1d65's fix).
 */
export interface GlobPreview {
  matched: number
  files_known: number
  sample: string[]
  unmatched_globs?: string[]
}

export interface ConventionListResponse {
  conventions: ConventionItem[]
  total: number
  by_severity: Record<string, number>
  total_bindings: number
}

export interface ConventionCreateInput {
  name: string
  description: string
  severity: string
  category: string
  scope: string
  audience?: string
  binding_conditions?: BindingConditions | null
  /** scope='path' only: the paths this rule governs, matched repo-relative. */
  path_globs?: string[]
}

export interface ConventionUpdateInput {
  name?: string
  description?: string
  severity?: string
  category?: string
  scope?: string
  audience?: string
  binding_conditions?: BindingConditions | null
  /** scope='path' only: the paths this rule governs, matched repo-relative. */
  path_globs?: string[]
  enabled?: boolean
  /**
   * The `content_hash` the editor opened (ADR-148). When the stored body has moved since, the
   * server refuses with 409 and writes nothing — see `isStaleEdit`.
   */
  expected_content_hash?: string
}

/** The body moved since the editor read it: 409 from a compare-and-set update (ADR-148). */
export function isStaleEdit(err: unknown): boolean {
  return axios.isAxiosError(err) && err.response?.status === 409
}

export function useConventions(projectId: string | undefined) {
  return useQuery({
    queryKey: ['conventions', projectId],
    queryFn: async () => {
      const resp = await apiClient.get<ConventionListResponse>(
        `/projects/${projectId}/conventions`,
      )
      return resp.data
    },
    enabled: !!projectId,
    staleTime: 30_000,
  })
}

export function useConventionDetail(projectId: string | undefined, fqn: string | null) {
  return useQuery({
    queryKey: ['convention-detail', projectId, fqn],
    queryFn: async () => {
      const encoded = encodeURIComponent(fqn!)
      const resp = await apiClient.get<ConventionItem>(
        `/projects/${projectId}/conventions/${encoded}`,
      )
      return resp.data
    },
    enabled: !!projectId && !!fqn,
    staleTime: 30_000,
  })
}

export function useCreateConvention(projectId: string | undefined) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (data: ConventionCreateInput) => {
      const resp = await apiClient.post<ConventionItem>(`/projects/${projectId}/conventions`, data)
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['conventions', projectId] })
    },
  })
}

export function useUpdateConvention(projectId: string | undefined) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ fqn, data }: { fqn: string; data: ConventionUpdateInput }) => {
      const encoded = encodeURIComponent(fqn)
      const resp = await apiClient.put<ConventionItem>(`/projects/${projectId}/conventions/${encoded}`, data)
      return resp.data
    },
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({ queryKey: ['conventions', projectId] })
      qc.invalidateQueries({ queryKey: ['convention-detail', projectId, variables.fqn] })
    },
    onError: (err, variables) => {
      // Someone changed the rule while the form was open. Fetch the current version so the panel
      // can show it beside the person's own text — nothing was written, and nothing is discarded.
      if (isStaleEdit(err)) {
        qc.invalidateQueries({ queryKey: ['conventions', projectId] })
        qc.invalidateQueries({ queryKey: ['convention-detail', projectId, variables.fqn] })
      }
    },
  })
}

export function useDeleteConvention(projectId: string | undefined) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (fqn: string) => {
      const encoded = encodeURIComponent(fqn)
      const resp = await apiClient.delete(`/projects/${projectId}/conventions/${encoded}`)
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['conventions', projectId] })
    },
  })
}

export function useRebindConventions(projectId: string | undefined) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async () => {
      const resp = await apiClient.post(`/projects/${projectId}/conventions/rebind`)
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['conventions', projectId] })
    },
  })
}

export function useApproveConvention(projectId: string | undefined) {
  const qc = useQueryClient()
  return useMutation<unknown, Error, string>({
    mutationFn: async (fqn: string) => {
      const resp = await apiClient.post(
        `/projects/${projectId}/conventions/${encodeURIComponent(fqn)}/approve`,
      )
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['conventions', projectId] })
    },
  })
}
