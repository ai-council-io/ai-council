import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { ProjectRepository } from '@/types/api'
import { publishPlan, type PublishPlan } from '../lib/publish-plan'
import type { ReviewProvenance } from '../lib/review-comment'
import { mergeRequestOf } from '../lib/review-changes'
import type { ReviewFinding } from './use-review-state'

/**
 * The merge request a line's findings can be published to, and the publish call.
 *
 * ## Why the address is asked for rather than remembered
 *
 * Nothing in Council holds the branch-to-MR link. The review watermark is keyed
 * by merge request and exists only once a review was dispatched, so it cannot
 * answer for a line nobody has reviewed; and a cached copy would be stale
 * exactly when a merge request has just been opened — the moment a person wants
 * to publish into it. The forge is asked every time, under the CALLER's own
 * identity.
 *
 * ## What this hook does NOT do
 *
 * It does not retry the publish. `retry_idempotent_grpc` wraps the reads on the
 * gateway's review router because a repeat read costs a round trip; a repeat
 * POST costs a SECOND COMMENT, visible to the author's whole team, and no forge
 * offers an idempotency key for a note. So at-least-once here would trade a
 * silent loss for a silent duplication — the worse of the two, because a
 * duplicate is seen by everybody and a loss by nobody.
 *
 * What prevents the duplicate is the JOURNAL, not the absence of a retry: every
 * note and line comment Council publishes names the fingerprints it carries, and
 * `usePublishedFindings` reads them back from the merge request itself. The page
 * previews only what the merge request does not hold yet, and review-service
 * refuses (409, naming the note) a finding it already holds — so a second press,
 * or a second tab, posts nothing twice. Notes published before 2026-09-23 carry
 * no marker and are the one population this cannot recognise.
 */

/** A person — or, on GitHub, a team — named on a merge request. */
export interface MergeRequestPerson {
  /** The handle the forge filters and mentions by: GitLab username, GitHub login, a team's `org/slug`. */
  username: string
  /** The display name when the forge sends one — empty for a GitHub user, whose listing carries only the login. */
  name: string
}

export interface OpenMergeRequest {
  provider_mr_id: string
  number: number
  title: string
  /** A branch of the repository the head lives in — ANOTHER repository for a fork. */
  source_branch: string
  target_branch: string
  web_url: string
  /** The branch tip. NEVER `merge_commit_sha`, which is empty while open. */
  head_sha: string
  /**
   * The Council line the merge request is reviewed on (ADR-181): its source branch when it was
   * opened from this repository, `pull/<n>` / `merge-requests/<n>` when from a fork. Read it
   * through `lineOf`, which knows what an empty one from an older forge-service means.
   */
  line: string
  source_is_fork: boolean
  /** `owner/name` of the repository the head lives in, when the forge names it (GitHub). */
  source_repository: string
  /**
   * Who opened it. `null` — or no key at all, from a gateway older than the field — when the
   * forge named nobody. Read it through `authorOf`.
   */
  author?: MergeRequestPerson | null
  /**
   * Who is asked to review it, in the forge's order: `[]` is the forge saying nobody, `null` (or
   * no key) the forge saying nothing. On GitHub only reviews still REQUESTED — GitHub drops a
   * person once they submit a review. Read it through `reviewersOf`.
   */
  reviewers?: MergeRequestPerson[] | null
}

interface OpenMergeRequestsResponse {
  merge_requests: OpenMergeRequest[]
  /** The answer filled the page, so more may be open than are listed. */
  capped: boolean
}

/** Whether a repository has a forge that can be asked at all. */
function askable(provider: string | undefined, providerRepoId: string | undefined): boolean {
  return !!provider && provider !== 'local' && !!providerRepoId
}

/**
 * ONE definition of "the open merge requests of a repository", so the page's list
 * and a review's panel share the cache entry instead of asking the forge twice.
 *
 * `enabled` is off for a repository with no forge behind it: a local repository
 * cannot hold a merge request, and asking would turn project state into an error
 * the screen would have to explain.
 */
function openMergeRequestsKey(provider: string | undefined, providerRepoId: string | undefined) {
  return ['open-merge-requests', provider, providerRepoId] as const
}

function openMergeRequestsQuery(
  provider: string | undefined,
  providerRepoId: string | undefined,
) {
  return {
    queryKey: openMergeRequestsKey(provider, providerRepoId),
    queryFn: async () => {
      const { data } = await apiClient.get<OpenMergeRequestsResponse>(
        `/auth/forge/${provider}/repos/${providerRepoId}/open-merge-requests`,
      )
      return data
    },
    enabled: askable(provider, providerRepoId),
    staleTime: 30_000,
    // One attempt. A forge that refused is a state the person must SEE — an
    // expired credential reported as a slow spinner reads as "there is no merge
    // request", which is the one thing it does not mean.
    retry: false,
  }
}

/** Every merge request open in one forge repository. */
export function useOpenMergeRequests(
  provider: string | undefined,
  providerRepoId: string | undefined,
) {
  return useQuery(openMergeRequestsQuery(provider, providerRepoId))
}

/** One repository's open merge requests, as the page read them. */
export interface RepoMergeRequests {
  repoId: string
  /** False for a repository with no forge behind it: there is nothing to ask. */
  askable: boolean
  /** Undefined while the forge has not answered, or when it could not be asked. */
  mergeRequests: OpenMergeRequest[] | undefined
  error: unknown
  /** The forge's answer filled the page: more may be open than `mergeRequests` holds. */
  capped?: boolean
  /** The forge behind the repository — what a merge request from a fork is named after. */
  provider?: string
}

/**
 * The open merge requests of every repository of a project, one read per forge
 * repository, each under the VIEWER's forge identity.
 *
 * What it does NOT do: fold a refusal into "none open". A repository whose forge
 * could not be asked answers with its error and no list, so the page can say
 * which repository it could not see instead of drawing it as quiet.
 */
export function useProjectMergeRequests(
  repositories: readonly Pick<ProjectRepository, 'id' | 'provider' | 'provider_repo_id'>[],
): RepoMergeRequests[] {
  const results = useQueries({
    queries: repositories.map((r) =>
      openMergeRequestsQuery(r.provider, r.provider_repo_id ?? undefined),
    ),
  })
  return repositories.map((r, i) => ({
    repoId: r.id,
    askable: askable(r.provider, r.provider_repo_id ?? undefined),
    mergeRequests: results[i]?.data?.merge_requests,
    error: results[i]?.error ?? null,
    capped: results[i]?.data?.capped ?? false,
    provider: r.provider,
  }))
}

/** One finding to hang on its line, with exactly the text the preview showed for it. */
export interface LineCommentInput {
  fingerprint: string
  body: string
}

export interface PublishFindingInput {
  projectId: string
  provider: string
  provider_repo_id: string
  provider_mr_id: string
  /** The note, exactly as the preview showed it. EMPTY when every finding goes on its line. */
  body: string
  /** The findings the note carries — what the merge request's journal records. */
  fingerprints: string[]
  /**
   * Findings to hang on their lines (ADR-162). No place travels with them: where
   * each hangs is read by review-service from the stored review of `repo_id` /
   * `branch`, so a page opened before a newer run cannot aim a comment.
   */
  line_comments: LineCommentInput[]
  repo_id: string
  branch: string
}

/**
 * What happened to one comment. Only `refused` proves nothing was created — the
 * forge said no. `unconfirmed` may have landed (the call failed in transit), and
 * `not_attempted` was held back after an unconfirmed one.
 */
export type PostState = 'posted' | 'refused' | 'unconfirmed' | 'not_attempted'

export interface LineCommentOutcome {
  fingerprint: string
  state: PostState
  /** Set exactly when `state` is `posted`. */
  provider_note_id: string
  published_at_seconds: number | null
  /** Why, whenever `state` is not `posted`, in words a person reads. */
  reason: string
}

/** One finding a merge request already holds, and the note that holds it. */
export interface PublishedFinding {
  fingerprint: string
  provider_note_id: string
  author_username: string
  /** Epoch seconds, `null` when the forge did not date the note. */
  published_at_seconds: number | null
}

interface PublishedFindingsResponse {
  published: PublishedFinding[]
}

function journalKey(
  projectId: string,
  provider: string | undefined,
  providerRepoId: string | undefined,
  providerMrId: string | undefined,
) {
  return ['review-journal', projectId, provider, providerRepoId, providerMrId] as const
}

/**
 * Which findings a merge request already holds, read from its OWN notes.
 *
 * Asked every time the control mounts, under the viewer's forge identity, for the
 * reason the open merge requests are: a remembered answer is stale exactly when a
 * colleague has just published. A journal that could not be read is an ERROR the
 * screen must show — never an empty list, which would read as "holds nothing" and
 * offer to publish everything again.
 */
export function usePublishedFindings(
  projectId: string,
  provider: string | undefined,
  providerRepoId: string | undefined,
  providerMrId: string | undefined,
) {
  return useQuery({
    queryKey: journalKey(projectId, provider, providerRepoId, providerMrId),
    queryFn: async () => {
      const { data } = await apiClient.get<PublishedFindingsResponse>(
        `/projects/${projectId}/review-comments`,
        {
          params: {
            provider,
            provider_repo_id: providerRepoId,
            provider_mr_id: providerMrId,
          },
        },
      )
      return data
    },
    enabled: askable(provider, providerRepoId) && !!providerMrId,
    staleTime: 0,
    retry: false,
  })
}

export interface PublishedComment {
  provider_note_id: string
  author_username: string
  /**
   * Epoch SECONDS, and `null` when the forge did not date the note.
   *
   * Not a string: the wire carries `ai_council.common.v1.Timestamp`, a MESSAGE.
   * This was typed `created_at: string` until 2026-09-11 and the gateway schema
   * agreed with it — so every SUCCESSFUL publish answered 500, after the comment
   * had already landed in somebody else's merge request. `null` rather than `0`,
   * because an unset Timestamp arrives as `seconds=0`, which is 1970 rather than
   * "not dated".
   */
  created_at_seconds: number | null
  /** The fingerprints the note's marker names — EMPTY when no note was posted. */
  recorded: string[]
  /** One per line comment sent, in the order sent (ADR-162). */
  line_comments: LineCommentOutcome[]
  /**
   * The note's outcome whenever a note was sent; EMPTY when none was. A lone note
   * the forge refused fails the request instead — nothing was created.
   */
  note_state: PostState | ''
  note_reason: string
}

export function usePublishFinding() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ projectId, ...body }: PublishFindingInput) => {
      const { data } = await apiClient.post<PublishedComment>(
        `/projects/${projectId}/review-comments`,
        body,
      )
      return data
    },
    // Never. See the module docstring: a repeat POST after a lost reply is the
    // duplicate the journal exists to prevent; the person reads the journal.
    retry: false,
    // Settled, not only succeeded: a refusal ("already on the merge request") is
    // also news about what it holds, and the journal is what the control reads.
    // The open merge requests too: "!12 has commits the review has not seen" is
    // news about the head the plan placed lines by, and a stale head would offer
    // the same refused line comments again.
    onSettled: (_data, _error, input) => {
      void queryClient.invalidateQueries({
        queryKey: journalKey(
          input.projectId, input.provider, input.provider_repo_id, input.provider_mr_id,
        ),
      })
      void queryClient.invalidateQueries({
        queryKey: openMergeRequestsKey(input.provider, input.provider_repo_id),
      })
    },
  })
}

/** The plan for one branch, from the reads it rests on (`lib/publish-plan.ts`). */
export function usePublishPlan({
  projectId,
  branch,
  findings,
  provider,
  providerRepoId,
  provenance,
}: {
  projectId: string
  branch: string
  findings: ReviewFinding[]
  /** The repository's forge, or `local` when it has none. Empty while unknown. */
  provider: string
  providerRepoId: string
  /** Which commit and model the stored review names — each empty when not recorded. */
  provenance: ReviewProvenance
}): PublishPlan {
  const mergeRequests = useOpenMergeRequests(provider, providerRepoId)
  const target = mergeRequestOf(mergeRequests.data?.merge_requests, branch)
  const journal = usePublishedFindings(projectId, provider, providerRepoId, target?.provider_mr_id)
  return publishPlan({ branch, findings, provider, mergeRequests, journal, provenance })
}
