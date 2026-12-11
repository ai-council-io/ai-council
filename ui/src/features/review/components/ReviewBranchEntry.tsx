import { useId, useMemo, useState } from 'react'
import { GitBranch, Loader2, Play } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { useBranches, type BranchItem } from '@/features/branches/api/use-branches'
import { useCanOnProject } from '@/features/projects/lib/use-can-manage-project'
import type { Project } from '@/types/api'
import { useLineRun, type LineAddress } from '../api/use-review-run'
import { LineRunStatus, MayNotRun } from './RunReviewControl'

/** Module-level so the identity is stable across renders (React 19's getSnapshot). */
const NO_BRANCHES: BranchItem[] = []

/**
 * "Review a branch": the first review of a line nobody has reviewed (ADR-146).
 *
 * ## What this does NOT do
 *
 * It does not judge whether a branch CAN be reviewed. The listing below offers
 * the branches a reviewer would pick, and the field still takes any name: a
 * branch pushed a minute ago is not in the listing until the next pass, and
 * refusing to send it would make "Council has not read it yet" look like "it
 * does not exist". The service answers that question — with a sentence, a value,
 * and, where one exists, a remedy the status below offers.
 *
 * ## Why it exists
 *
 * The only button that started a review used to sit inside a line that already
 * HAD review state, so a branch could be reviewed only after it had been
 * reviewed. Measured 2026-09-11: every mount of the run control was inside the
 * queue's detail panel. This entry is the door for everything else.
 *
 * ## Which branches are offered
 *
 * Those of the chosen repository that are a change somebody is making: active,
 * not the base line (there is nothing to compare it against), not a root (no
 * base on record), newest commit first — the branch a person just pushed is the
 * one they came to review. Not the lines of merge requests opened from forks
 * (ADR-181): a repository like keycloak has hundreds, and they would bury its
 * branches. They are reviewed from their merge request's card — and the field
 * still takes one, `pull/<n>`, for a merge request the list does not show.
 *
 * ## The form is locked while its review runs
 *
 * The status under the form describes the line that was SENT. Editing the field
 * mid-run would leave it describing a different branch from the one on screen,
 * so the field and the selector wait. Changing the line after a run ended clears
 * what that run left, for the same reason.
 *
 * The look is the page's own, borrowed and not invented: `h-8 text-xs` fields
 * like the Conventions toolbar, the width-bounded native select the Knowledge
 * branch picker measured, the app's `Button` and `Dialog`.
 *
 * ## The run outlives the dialog
 *
 * The form lives in a dialog behind the header's button, and the RUN lives in this
 * component, which stays mounted when the dialog closes — so closing it mid-review
 * loses nothing, and the button says "Reviewing…" until the run ends.
 */
export function ReviewBranchEntry({
  projectId,
  project,
  isReviewed,
  onOpen,
}: {
  projectId: string
  project: Pick<Project, 'id' | 'owner_id' | 'repositories'>
  /** Whether the queue lists this line yet — "Open the review" waits for it. */
  isReviewed: (line: LineAddress) => boolean
  onOpen: (line: LineAddress) => void
}) {
  const repositories = project.repositories ?? []
  const [open, setOpen] = useState(false)
  const [chosenRepo, setChosenRepo] = useState('')
  const [branch, setBranch] = useState('')
  const listId = useId()

  const run = useLineRun(projectId)
  const { data: listing, error: listingError } = useBranches(open ? projectId : undefined)
  const canOnProject = useCanOnProject()
  const mayRun = canOnProject(project, 'review', 'run')
  const mayAnalyse = canOnProject(project, 'graph', 'edit')

  // The chosen repository, or the first one while nobody has chosen.
  const repoId = chosenRepo || repositories[0]?.id || ''
  const offered = useMemo(
    () => reviewableBranches(listing?.branches ?? NO_BRANCHES, repoId),
    [listing, repoId],
  )

  if (repositories.length === 0) return null

  const locked = run.busy
  const name = branch.trim()

  const choose = (next: { repo?: string; branch?: string }) => {
    // What the last run left on screen belongs to the line it was sent for.
    if (run.line) run.reset()
    if (next.repo !== undefined) setChosenRepo(next.repo)
    if (next.branch !== undefined) setBranch(next.branch)
  }

  const sent = run.line
  const completed = sent && (
    <p className="text-sm text-muted-foreground">
      Review of <span className="font-mono">{sent.branch}</span> finished.{' '}
      {isReviewed(sent) ? (
        <Button
          variant="link"
          size="sm"
          className="h-auto p-0 text-sm"
          onClick={() => {
            setOpen(false)
            onOpen(sent)
          }}
        >
          Open the review
        </Button>
      ) : (
        'Adding it to the list…'
      )}
    </p>
  )

  return (
    <>
      <Button size="sm" variant="outline" className="gap-1.5" onClick={() => setOpen(true)}>
        {locked ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
        ) : (
          <GitBranch className="h-3.5 w-3.5" />
        )}
        {locked ? 'Reviewing…' : 'Review a branch'}
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[85vh] max-w-lg overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Review a branch</DialogTitle>
            <DialogDescription>
              Check a branch against the project's rules before it has a merge request.
            </DialogDescription>
          </DialogHeader>
          <section aria-label="Review a branch" className="min-w-0 space-y-3">
            <form
              className="flex flex-wrap items-end gap-3"
              onSubmit={(e) => {
                e.preventDefault()
                if (name && mayRun && !locked) run.start({ repoId, branch: name })
              }}
            >
              {repositories.length > 1 && (
                <label className="flex min-w-0 flex-col gap-1 text-xs text-muted-foreground">
                  Repository
                  <select
                    value={repoId}
                    disabled={locked}
                    onChange={(e) => choose({ repo: e.target.value })}
                    className="h-8 min-w-0 max-w-[14rem] truncate rounded-md border bg-background px-2 text-xs text-foreground"
                  >
                    {repositories.map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.name}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              <label className="flex min-w-0 flex-1 flex-col gap-1 text-xs text-muted-foreground">
                Branch
                <Input
                  list={listId}
                  value={branch}
                  disabled={locked}
                  onChange={(e) => choose({ branch: e.target.value })}
                  placeholder="feature/name"
                  autoComplete="off"
                  spellCheck={false}
                  className="h-8 max-w-sm font-mono text-xs md:text-xs"
                />
                <datalist id={listId}>
                  {offered.map((b) => (
                    <option key={b} value={b} />
                  ))}
                </datalist>
              </label>
              <Button type="submit" size="sm" disabled={!name || !mayRun || locked}>
                <Play className="mr-1.5 h-3.5 w-3.5" />
                {locked ? 'Reviewing…' : 'Review'}
              </Button>
            </form>

            {!mayRun && <MayNotRun />}

            {listingError != null && (
              <p className="text-xs text-muted-foreground">
                The branch list could not be read, so nothing is offered — type the branch
                name; the review says whether AI Council knows it.
              </p>
            )}

            <LineRunStatus run={run} mayAnalyse={mayAnalyse} completed={completed || undefined} />
          </section>
        </DialogContent>
      </Dialog>
    </>
  )
}

/**
 * The names a reviewer would pick in one repository, newest commit first.
 *
 * Deduplicated by name: the listing is per (repository, branch), and within one
 * repository a name is a branch.
 */
function reviewableBranches(branches: BranchItem[], repoId: string): string[] {
  const picked = branches.filter(
    (b) =>
      b.repo_id === repoId
      && b.status === 'active'
      && !b.is_base
      && b.parent !== ''
      && !(b.merge_request > 0),
  )
  const when = (b: BranchItem) => {
    const t = Date.parse(b.tip_committed_at)
    return Number.isNaN(t) ? 0 : t
  }
  picked.sort((a, b) => when(b) - when(a))
  return [...new Set(picked.map((b) => b.name))]
}
