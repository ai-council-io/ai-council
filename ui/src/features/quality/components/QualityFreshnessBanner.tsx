import { useQueryClient } from '@tanstack/react-query'
import { Clock, RefreshCw } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { useStartAnalysis } from '@/features/analysis/api/use-start-analysis'
import { useProject } from '@/features/projects/api/use-project'
import { formatRelative } from '@/features/workspace/lib/format-relative'
import { extractApiError } from '@/lib/api-errors'

/**
 * Quality "data as of X" freshness banner (T11.4, ADR-027 two-speed analysis).
 *
 * The Quality page is fed by the nightly BATCH pipeline (smells L8, quality L9),
 * so its data is "as of <last batch run>", not live. This strip surfaces that
 * timestamp (sourced from ``project.last_batch_at``) and offers a manual
 * "Refresh now" that triggers a full re-analysis (ADR-027's ad-hoc "Run full
 * quality analysis" — the batch layers are refreshed as part of it).
 */
function isoToEpochSeconds(iso: string): number {
  const ms = Date.parse(iso)
  return Number.isNaN(ms) ? 0 : Math.floor(ms / 1000)
}

export function QualityFreshnessBanner({
  projectId,
}: {
  projectId: string | undefined
}) {
  const { data: project } = useProject(projectId)
  const startAnalysis = useStartAnalysis()
  const queryClient = useQueryClient()

  if (!projectId) return null

  const epoch = project?.last_batch_at
    ? isoToEpochSeconds(project.last_batch_at)
    : 0

  const asOf = epoch
    ? `Metrics as of ${new Date(epoch * 1000).toLocaleString()} (${formatRelative(epoch)})`
    : 'Metrics not yet analysed'

  const handleRefresh = () => {
    startAnalysis.mutate(
      { project_id: projectId },
      {
        onSuccess: () => {
          toast.success('Quality refresh started', {
            description: 'Metrics update when the analysis completes.',
          })
          // Nudge the project query so the "as of" line refreshes once the
          // batch run stamps a new last_batch_at.
          queryClient.invalidateQueries({ queryKey: ['project', projectId] })
        },
        onError: (err: unknown) => {
          toast.error('Could not start refresh', {
            description:
              extractApiError(err, 'Please try again.'),
          })
        },
      },
    )
  }

  return (
    <div
      className="flex items-center justify-between gap-3 rounded-md border bg-muted/30 px-3 py-2 text-sm text-muted-foreground"
      data-testid="quality-freshness-banner"
    >
      <span className="flex items-center gap-2">
        <Clock className="h-4 w-4 shrink-0" />
        <span data-testid="quality-freshness-asof">{asOf}</span>
      </span>
      <Button
        variant="outline"
        size="sm"
        onClick={handleRefresh}
        disabled={startAnalysis.isPending}
        data-testid="quality-refresh-button"
      >
        <RefreshCw
          className={`h-3.5 w-3.5 ${startAnalysis.isPending ? 'animate-spin' : ''}`}
        />
        {startAnalysis.isPending ? 'Starting…' : 'Refresh now'}
      </Button>
    </div>
  )
}
