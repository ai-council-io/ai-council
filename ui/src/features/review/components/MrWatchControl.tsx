import { useState } from 'react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Switch } from '@/components/ui/switch'
import { Label } from '@/components/ui/label'
import { GrantName } from '@/components/common/PermissionNote'
import { grantLabel } from '@/features/admin/roles/catalog'
import { useCanOnProject } from '@/features/projects/lib/use-can-manage-project'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import type { Project } from '@/types/api'
import { useSetMrWatch } from '../api/use-mr-watch'
import type { OpenMergeRequest } from '../api/use-publish-review'
import type { LineAddress } from '../api/use-review-run'
import { MrSweepStatus } from './MrSweepStatus'

/** A module-level constant: `?? []` in render would be a new array on every read. */
const EMPTY_REPOSITORIES: NonNullable<Project['repositories']> = []

function formatSince(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  })
}

/**
 * The one switch that makes review watch a project's merge requests: every
 * request opened AFTER it is turned on is reviewed here at each new head
 * (review Step 6). It publishes NOTHING: design B7 says a run never writes out
 * on its own, and until 2026-09-23 this sentence promised the opposite — "the
 * findings published to it" — for a sweep that has never published. Publishing
 * stays a person's act, on the review page. The state and its moment are the
 * server's stamp, never the click, because that stamp is the sweep's watermark.
 *
 * Turning it costs model time on the owner's account, so it answers to
 * `Code Review · Edit` (the owner holds it by owning, ADR-120).
 * A reader sees whether it is on and which grant changes it — not a switch that
 * answers 403.
 *
 * While it is on, the sweep's last look sits under it (`MrSweepStatus`, ADR-147): a
 * switch that is on and a sweep that is reviewing are different facts, and until that
 * block existed only Temporal could tell them apart.
 */
export function MrWatchControl({
  project,
  isReviewed,
  onOpen,
  listedMergeRequest,
}: Readonly<{
  project: Pick<Project, 'id' | 'owner_id' | 'mr_watch_enabled_at' | 'repositories'>
  /** Whether the review queue lists a line, so the sweep's list only links to real ones. */
  isReviewed?: (address: LineAddress) => boolean
  onOpen?: (address: LineAddress) => void
  /** The page's listing of a merge request, by the forge's id — it knows the line (ADR-181). */
  listedMergeRequest?: (repoId: string, providerMrId: string) => OpenMergeRequest | undefined
}>) {
  const canOnProject = useCanOnProject()
  const mayChange = canOnProject(project, 'review', 'edit')
  const setWatch = useSetMrWatch(project.id)
  const since = project.mr_watch_enabled_at ?? null
  const on = since !== null

  const toggle = (next: boolean) =>
    setWatch.mutate(next, {
      onSuccess: (data) =>
        toast.success(
          data.enabled
            ? 'Reviewing new merge requests automatically'
            : 'Stopped reviewing new merge requests automatically',
        ),
      onError: (err) => toast.error(extractApiError(err, 'Could not change merge-request review')),
    })

  return (
    <div className="flex max-w-sm items-start gap-3">
      <Switch
        id="mr-watch"
        checked={on}
        onCheckedChange={toggle}
        disabled={!mayChange || setWatch.isPending}
        aria-label="Review new merge requests automatically"
        className="mt-0.5"
      />
      <div className="min-w-0 space-y-0.5">
        <Label htmlFor="mr-watch" className="text-sm font-medium">
          Review new merge requests automatically
        </Label>
        <p className="text-xs text-muted-foreground">
          {on
            ? `On since ${formatSince(since)}. Every merge request opened since then is reviewed at each new commit; publishing to it stays your decision.`
            : 'Off. When on, every merge request opened from then on is reviewed at each new commit; publishing stays your decision.'}
        </p>
        {!mayChange && (
          <p className="text-xs text-muted-foreground">
            Changing it needs <GrantName>{grantLabel('project_feature', 'review', 'edit')}</GrantName>.
          </p>
        )}
        {on && (
          <MrSweepStatus
            projectId={project.id}
            watchingSince={since}
            repositories={project.repositories ?? EMPTY_REPOSITORIES}
            isReviewed={isReviewed}
            onOpen={onOpen}
            listedMergeRequest={listedMergeRequest}
          />
        )}
      </div>
    </div>
  )
}

/**
 * The page header's door to the switch above: whether merge requests are reviewed
 * automatically, as a status one glance reads — a dot and two words — and the switch,
 * its explanation and the sweep's last look behind it.
 *
 * The switch lived in the header itself, with a paragraph beside it; it is a setting
 * a person changes once, not something to read on every visit, so it steps back
 * behind a button that still says, at all times, which way it is set.
 */
export function AutoReviewButton({
  project,
  isReviewed,
  onOpen,
  listedMergeRequest,
}: Readonly<{
  project: Pick<Project, 'id' | 'owner_id' | 'mr_watch_enabled_at' | 'repositories'>
  isReviewed?: (address: LineAddress) => boolean
  onOpen?: (address: LineAddress) => void
  listedMergeRequest?: (repoId: string, providerMrId: string) => OpenMergeRequest | undefined
}>) {
  const [open, setOpen] = useState(false)
  const on = (project.mr_watch_enabled_at ?? null) !== null
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm" className="gap-2">
          <span
            aria-hidden
            className={cn('size-2 rounded-full', on ? 'bg-emerald-500' : 'bg-muted-foreground/40')}
          />
          Auto-review {on ? 'on' : 'off'}
        </Button>
      </DialogTrigger>
      <DialogContent className="max-h-[85vh] max-w-lg overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Automatic review</DialogTitle>
          <DialogDescription>
            Merge requests reviewed at each new commit, without anyone asking.
          </DialogDescription>
        </DialogHeader>
        <MrWatchControl
          project={project}
          isReviewed={isReviewed}
          listedMergeRequest={listedMergeRequest}
          // Opening a review from the sweep's list leaves the dialog behind.
          onOpen={
            onOpen
              ? (address) => {
                  setOpen(false)
                  onOpen(address)
                }
              : undefined
          }
        />
      </DialogContent>
    </Dialog>
  )
}
