import { Fragment } from 'react'
import { useNavigate } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { LogOutput } from '@/components/common/LogOutput'
import { useAnalysisJobs } from '../api/use-analysis-jobs'
import { Activity, AlertTriangle, Info } from 'lucide-react'
import type { JobSummary } from '@/types/api'

import { hasWarnings, jobStatusTone } from '../lib/job-status'
import { StartCommits } from './StartCommits'

import { formatDuration, formatAbsoluteDate } from '@/lib/format-date'

function formatTime(iso: string | null): string {
  if (!iso) return '-'
  return formatAbsoluteDate(iso)
}

interface AnalysisHistoryProps {
  projectId: string
  onStartAnalysis: () => void
}

export function AnalysisHistory({ projectId, onStartAnalysis }: AnalysisHistoryProps) {
  const navigate = useNavigate()
  const { data, isLoading } = useAnalysisJobs(projectId)

  if (isLoading) {
    return (
      <div className="flex justify-center py-8">
        <LoadingSpinner size={24} />
      </div>
    )
  }

  const jobs = data?.jobs ?? []

  if (jobs.length === 0) {
    return (
      <div className="flex flex-col items-center gap-4 py-8">
        <p className="text-sm text-muted-foreground">
          No analysis runs yet. Start one to see results here.
        </p>
        <Button variant="outline" onClick={onStartAnalysis}>
          <Activity className="mr-2 h-4 w-4" />
          Start Analysis
        </Button>
      </div>
    )
  }

  const handleRowClick = (job: JobSummary) => {
    navigate(`/projects/${projectId}/analysis/${job.id}`)
  }

  return (
    <div className="overflow-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b text-left text-muted-foreground">
            <th className="pb-2 font-medium">Status</th>
            <th className="pb-2 font-medium">Started</th>
            <th className="pb-2 font-medium">Commit</th>
            <th className="pb-2 font-medium">Duration</th>
            <th className="pb-2 font-medium">Layer</th>
            <th className="pb-2 font-medium text-right">Progress</th>
          </tr>
        </thead>
        <tbody>
          {jobs.map((job) => {
            const warned = hasWarnings(job)
            const notices = job.notices ?? []
            const noted = job.status === 'COMPLETED' && notices.length > 0
            return (
              <Fragment key={job.id}>
              <tr
                className={`cursor-pointer transition-colors hover:bg-accent/50 ${
                  warned || noted ? '' : 'border-b'
                }`}
                onClick={() => handleRowClick(job)}
              >
                <td className="py-2">
                  <span className="flex flex-wrap items-center gap-1.5">
                    <Badge className={jobStatusTone(job)}>
                      {job.status}
                    </Badge>
                    {warned && (
                      <Badge className="gap-1 bg-amber-500/10 text-amber-800 dark:text-amber-300">
                        <AlertTriangle className="h-3 w-3" />
                        warnings
                      </Badge>
                    )}
                  </span>
                </td>
                <td className="py-2 text-muted-foreground">{formatTime(job.started_at)}</td>
                <td className="max-w-56 py-2 pr-3">
                  <StartCommits
                    commits={job.commits}
                    running={job.status === 'RUNNING' || job.status === 'PENDING'}
                    compact
                  />
                </td>
                <td className="py-2 text-muted-foreground">
                  {formatDuration(job.started_at, job.finished_at)}
                </td>
                <td className="py-2 font-mono text-xs">{job.current_layer ?? '-'}</td>
                <td className="py-2 text-right">{Math.round(job.progress * 100)}%</td>
              </tr>
              {/* The message rides in its own row rather than a tooltip: a
                  warning nobody hovers over is a warning nobody reads, and this
                  is the surface where the last one went missing. Only completed
                  runs that actually lost work get the extra line. */}
              {warned && (
                <tr
                  className={`cursor-pointer hover:bg-accent/50 ${noted ? '' : 'border-b'}`}
                  onClick={() => handleRowClick(job)}
                >
                  <td colSpan={6} className="pb-2 pr-2">
                    <LogOutput tone="warning" className="max-h-32">
                      {job.error_message ?? ''}
                    </LogOutput>
                  </td>
                </tr>
              )}
              {/* A notice rides in its own row for the same reason as a warning, in the
                  neutral tone: it tells, it does not ask for a fix. */}
              {noted && (
                <tr
                  className="cursor-pointer border-b hover:bg-accent/50"
                  onClick={() => handleRowClick(job)}
                  data-testid="job-notices-row"
                >
                  <td colSpan={6} className="pb-2 pr-2">
                    <div className="flex items-start gap-1.5">
                      <Info className="mt-1.5 h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                      <LogOutput tone="muted" className="max-h-32 min-w-0 flex-1">
                        {notices.join('\n')}
                      </LogOutput>
                    </div>
                  </td>
                </tr>
              )}
              </Fragment>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
