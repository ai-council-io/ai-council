import { Link } from 'react-router'
import { AlertTriangle, Bug, ChevronRight } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useDefectCounts } from '../api/use-defects'
import { SEVERITIES, type DefectCounts } from '../lib/defect-register'
import { defectSeverityAccent } from '../lib/severity-look'

/**
 * Open defects by severity on the project's own page, read from the default-branch view — graph-service's
 * counts of the register, the ones `list_defects` prints, with no rows on the wire (DF-7.7). A register
 * with entries in no status count says so here too: "3 open" beside a hidden gap would read as the whole
 * answer.
 */
export function ProjectDefectsCard({ projectId }: Readonly<{ projectId: string }>) {
  const { data, isError } = useDefectCounts(projectId)
  if (!data && !isError) return null
  return (
    <div className="rounded-lg border bg-card p-4" data-testid="defects-card">
      {data ? (
        <OpenBySeverity projectId={projectId} counts={data} />
      ) : (
        <p className="text-sm text-muted-foreground">The defect register could not be read.</p>
      )}
    </div>
  )
}

function OpenBySeverity({ projectId, counts }: Readonly<{ projectId: string; counts: DefectCounts }>) {
  const open = counts.by_status.open + counts.by_status['in-progress']
  const withoutStatus = counts.by_status.none + counts.by_status.several
  return (
    <>
      <p className="mb-3 flex items-center gap-2 text-xs font-medium uppercase tracking-wider text-muted-foreground">
        <Bug className="h-3.5 w-3.5" />
        Defects
      </p>
      <Link to={`/projects/${projectId}/defects`} className="group flex items-baseline gap-2">
        <span className="text-3xl font-bold tabular-nums tracking-tight">{open}</span>
        <span className="text-sm text-muted-foreground group-hover:text-foreground">open defects</span>
        <ChevronRight className="ml-auto h-4 w-4 self-center text-muted-foreground/40 transition-colors group-hover:text-foreground/60" />
      </Link>
      <SeverityCounts counts={counts} />
      {withoutStatus > 0 && (
        <p className="mt-2 flex items-center gap-1.5 text-xs text-amber-700 dark:text-amber-400">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
          {withoutStatus} without a status — in no count above
        </p>
      )}
    </>
  )
}

function SeverityCounts({ counts }: Readonly<{ counts: DefectCounts }>) {
  return (
    <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1">
      {SEVERITIES.map((s) => (
        <span key={s} className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <span className={cn('h-2 w-2 rounded-full', defectSeverityAccent(s).dot)} />
          <span className="font-medium tabular-nums text-foreground">{counts.open_by_severity[s]}</span> {s}
        </span>
      ))}
    </div>
  )
}
