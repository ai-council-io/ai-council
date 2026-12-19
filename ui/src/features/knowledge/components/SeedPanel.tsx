import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { History, Loader2 } from 'lucide-react'
import { toast } from 'sonner'
import { formatRelativeTime } from '@/lib/format-date'
import { extractApiError } from '@/lib/api-errors'
import { useKnowledgeSeedRuns, useSeedKnowledge } from '../api/use-knowledge'
import type { KnowledgeSeedRun } from '@/types/api'

const EMPTY_RUNS: KnowledgeSeedRun[] = []

function summarise(run: KnowledgeSeedRun): string {
  if (run.status === 'failed') return run.reason || 'Could not read the history.'
  const parts: string[] = []
  if (run.captured > 0) parts.push(`${run.captured} new`)
  if (run.already_captured > 0) parts.push(`${run.already_captured} already captured`)
  // Never folded into the totals: a run that stopped at its cap must not read
  // like one that covered the whole history. Three states, and the third is the
  // point — a run that never enumerated the history cannot say it covered it,
  // so it says so instead of staying quiet (audit AF-71).
  if (run.history_truncated === true) parts.push('stopped at the cap, more history unread')
  else if (run.history_truncated !== false) parts.push('coverage not measured')
  if (run.failed_units > 0) parts.push(`${run.failed_units} could not be read`)
  return parts.length > 0 ? parts.join(' · ') : 'Nothing new to capture'
}

/**
 * Fill the knowledge base from the project's merge-request history (AM-11.3).
 *
 * Runs by itself on a schedule for every project that has not been seeded; this
 * is the button for filling one now, and the record of what the last runs did.
 */
export function SeedPanel({ projectId, canEdit }: { projectId: string | undefined; canEdit: boolean }) {
  const seedMutation = useSeedKnowledge(projectId)
  const { data } = useKnowledgeSeedRuns(projectId)
  const runs = data?.runs ?? EMPTY_RUNS

  const fill = () =>
    seedMutation.mutate(undefined, {
      onSuccess: (result) => {
        toast.success(
          result.started
            ? `Reading the history of ${result.repositories} ${
                result.repositories === 1 ? 'repository' : 'repositories'
              }. Drafts appear under “Unreviewed”.`
            : 'A run is already going. Drafts appear under “Unreviewed”.',
        )
      },
      // The server names what is missing — a project with no forge repository,
      // or none whose owner has connected the forge. Repeating a generic
      // failure here would throw that away.
      onError: (error) => toast.error(extractApiError(error)),
    })

  return (
    <div className="rounded-md border bg-muted/30 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold">Fill from history</h3>
          <p className="text-xs text-muted-foreground">
            Reads the merge requests your repositories already have and drafts an entry
            for each one that explains a decision. Nothing is published — every draft
            waits for your review.
          </p>
        </div>
        {canEdit && <FillFromHistory pending={seedMutation.isPending} disabled={!projectId} onFill={fill} />}
      </div>

      {runs.length > 0 && (
        <ul className="mt-3 space-y-1.5 border-t pt-2">
          {runs.slice(0, 5).map((run) => (
            <li
              key={run.id}
              className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground"
            >
              <Badge
                variant={run.status === 'failed' ? 'destructive' : 'secondary'}
                className="text-[10px]"
              >
                {run.status === 'failed' ? 'failed' : 'read'}
              </Badge>
              <span className="font-mono">{run.provider_repo_id || run.repository_id}</span>
              <span>{summarise(run)}</span>
              {run.started_at && (
                <span className="ml-auto">{formatRelativeTime(run.started_at)}</span>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function FillFromHistory({ pending, disabled, onFill }: {
  pending: boolean
  disabled: boolean
  onFill: () => void
}) {
  return (
    <Button variant="outline" size="sm" className="gap-1 shrink-0" onClick={onFill} disabled={pending || disabled}>
      {pending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <History className="h-3.5 w-3.5" />}
      Fill from history
    </Button>
  )
}
