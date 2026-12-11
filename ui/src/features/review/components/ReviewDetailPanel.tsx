import { useMemo } from 'react'
import { ExternalLink, X } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader } from '@/components/ui/card'
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import { useBranches } from '@/features/branches/api/use-branches'
import { useProject } from '@/features/projects/api/use-project'
import { useCanOnProject } from '@/features/projects/lib/use-can-manage-project'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import { useMarkNotAnIssue, useRestoreFinding } from '../api/use-not-an-issue'
import { usePublishFinding, usePublishPlan } from '../api/use-publish-review'
import { useReviewState, type ReviewFinding } from '../api/use-review-state'
import { countBySeverity } from '../lib/feed-order'
import { checkForChange, fromReviewState } from '../lib/merge-check'
import { splitByMark } from '../lib/not-an-issue'
import type { PublishPlan } from '../lib/publish-plan'
import { reviewBase } from '../lib/review-base'
import { sourceLabel, type ReviewChange } from '../lib/review-changes'
import { ChangePeople } from './ChangePeople'
import { LineReview, type LineMarks } from './LineReview'
import { PublishAction, PublishNote } from './PublishFindingsControl'
import { RunReviewControl } from './RunReviewControl'
import { BranchKnowledgeDeltas } from '@/features/knowledge-review/components/BranchKnowledgeDeltas'

/** Module-level so the identity is stable across renders (React 19's getSnapshot). */
const NO_FINDINGS: ReviewFinding[] = []

/**
 * One change, opened: what it is, whether the review lets it go, what to fix, and
 * what to do next.
 *
 * Reads five things and joins them here, because each belongs to a different owner:
 * the stored review (review-service), the branch listing (the branch tip and what
 * it was cut from), the project (the repository's forge), the merge request (the
 * forge, under the viewer's identity) and what it already holds (its own notes).
 * None of them is carried through another's contract.
 *
 * The answer at the top is `checkForChange` — the same function the list card
 * calls with the same reads, so a card and its panel cannot disagree about one
 * merge request.
 *
 * Card with a pinned header and a scrolling body — the shape every detail panel in
 * this app has, including the ✕ that returns to the list.
 */
export function ReviewDetailPanel({
  projectId,
  change,
  onClose,
}: {
  projectId: string
  change: ReviewChange
  onClose: () => void
}) {
  const { repoId, branch } = change
  const { data: state, isLoading, error } = useReviewState(projectId, repoId, branch)
  // A second read beside the review, deliberately: the branch tip and what a
  // branch was cut from belong to the branch listing, not to review state.
  const { data: branchList, isLoading: branchesPending } = useBranches(projectId)
  // The repository's forge coordinates ride on the project response. Empty while
  // the project has not answered: "no forge" is said only about a repository that
  // HAS answered and named `local`.
  const { data: project } = useProject(projectId)
  const repositories = project?.repositories ?? []
  const repo = repositories.find((r) => r.id === repoId)
  const provider = repo?.provider ?? ''
  const providerRepoId = repo?.provider_repo_id ?? ''

  const findings = state?.findings ?? NO_FINDINGS
  // Everything that DECIDES reads the open findings only: the check, the counts and
  // what is offered for publication. A marked finding is listed in its own section
  // (ADR-162). Memoised so the plan below is handed one array per answer.
  const { open, marked } = useMemo(() => splitByMark(findings), [findings])
  const plan = usePublishPlan({
    projectId,
    branch,
    findings: open,
    provider,
    providerRepoId,
    // What the stored review names, and only that — the comment says what was not
    // recorded rather than filling it from the default model.
    provenance: {
      reviewedSha: state?.coverage?.reviewed_sha ?? '',
      reviewerModel: state?.coverage?.reviewer_model ?? '',
    },
  })
  const publish = usePublishFinding()
  const canOnProject = useCanOnProject()
  const mayPublish = project !== undefined && canOnProject(project, 'review', 'publish')
  const marks = useLineMarks(projectId, repoId, branch, {
    mayDismiss: project !== undefined && canOnProject(project, 'review', 'dismiss'),
  })

  const mr = targetOf(plan) ?? change.mergeRequest ?? undefined
  const check = checkForChange({
    repoId,
    branch,
    mergeRequest: mr,
    ...fromReviewState(state, isLoading, error),
    bySeverity: countBySeverity(open),
    dismissed: marked.length,
    branches: branchList?.branches,
    branchesPending,
  })
  const reviewed =
    check.status !== 'loading' && check.status !== 'unavailable' && check.status !== 'not-reviewed'

  return (
    <Card className="flex h-full flex-col overflow-hidden">
      <CardHeader className="shrink-0 border-b px-5 py-4">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 space-y-1.5">
            <h2
              className={cn(
                'break-words text-lg font-semibold leading-snug',
                !mr && 'font-mono text-base',
              )}
            >
              {mr ? mr.title || branch : branch}
            </h2>
            {(mr || repositories.length > 1) && (
              <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                {mr && (
                  <a
                    href={mr.web_url}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 font-mono hover:underline"
                  >
                    !{mr.number}
                    <ExternalLink className="h-3 w-3" />
                  </a>
                )}
                {mr && (
                  <span className="min-w-0 break-all font-mono">
                    {sourceLabel(mr)} → {mr.target_branch}
                  </span>
                )}
                {repositories.length > 1 && repo && <span>{repo.name}</span>}
              </p>
            )}
            {/* Who opened it and who reviews it — the line its card shows, from the same read. */}
            <ChangePeople change={change} />
          </div>
          <Button
            variant="ghost"
            size="icon"
            className="h-7 w-7 shrink-0"
            onClick={onClose}
            aria-label="Close review detail"
          >
            <X className="h-4 w-4" />
          </Button>
        </div>
      </CardHeader>
      <CardContent className="min-h-0 flex-1 overflow-y-auto px-5 py-5">
        <LineReview
          state={state}
          check={check}
          base={reviewBase(branchList?.branches, repoId, branch)}
          marks={marks}
          published={
            plan.kind === 'ready' ? { mergeRequest: plan.target.number, held: plan.held } : undefined
          }
          actions={
            <div className="space-y-3">
              <RunReviewControl
                projectId={projectId}
                project={project}
                repoId={repoId}
                branch={branch}
                again={reviewed}
                // This line was named by the forge's listing, Council's queue or a link Council
                // made — not typed into a field: a refusal a branch pass repairs means Council has
                // not caught up, and the press runs the pass itself rather than asking for two
                // more (ADR-181, 2026-09-29). A hand-edited address is the one way a typo reaches
                // here, and it costs at most two passes of the kind the schedule runs anyway.
                autoRemedy
                mergeRequest={
                  change.mergeRequest?.source_is_fork ? change.mergeRequest.number : undefined
                }
                // What the server says is going on with this line (ADR-184): a run this page did
                // not start, or a request waiting for its analysis — after a reload, too.
                activity={state?.activity}
                // Before a review there is nothing to publish, and reviewing is the
                // one next step — so it stands alone and primary.
                lead={
                  reviewed ? (
                    <PublishAction
                      projectId={projectId}
                      repoId={repoId}
                      provider={provider}
                      providerRepoId={providerRepoId}
                      plan={plan}
                      publish={publish}
                      mayPublish={mayPublish}
                    />
                  ) : undefined
                }
              />
              {reviewed && (
                <PublishNote branch={branch} plan={plan} publish={publish} mayPublish={mayPublish} />
              )}
            </div>
          }
        />
        {/* What this branch changed in the knowledge, beside its code (R-KR-44). */}
        {canOnProject(project, 'knowledge', 'view') && (
          <div className="mt-6">
            <BranchKnowledgeDeltas projectId={projectId} repoId={repoId} branch={branch} />
          </div>
        )}
      </CardContent>
    </Card>
  )
}

/**
 * "Not an issue" for one change: who is looking, and — with `review:dismiss` — marking
 * and restoring. A refusal is shown with the server's own words (a finding a newer run
 * replaced is a 404 that says to reload); the finding stays where it was, because the
 * list is re-read from the server rather than edited here.
 */
function useLineMarks(
  projectId: string,
  repoId: string,
  branch: string,
  { mayDismiss }: { mayDismiss: boolean },
): LineMarks {
  const { userId } = usePermissions()
  const markIt = useMarkNotAnIssue(projectId, repoId, branch)
  const restoreIt = useRestoreFinding(projectId, repoId, branch)
  const pending =
    (markIt.isPending ? markIt.variables : undefined)
    ?? (restoreIt.isPending ? restoreIt.variables : undefined)
    ?? null
  return {
    viewerId: userId,
    pending,
    onMark: mayDismiss
      ? (fingerprint) =>
          markIt.mutate(fingerprint, {
            onError: (err) => toast.error(`Not marked: ${extractApiError(err)}`),
          })
      : undefined,
    onRestore: mayDismiss
      ? (fingerprint) =>
          restoreIt.mutate(fingerprint, {
            onError: (err) => toast.error(`Not restored: ${extractApiError(err)}`),
          })
      : undefined,
  }
}

function targetOf(plan: PublishPlan) {
  return 'target' in plan ? plan.target : undefined
}
