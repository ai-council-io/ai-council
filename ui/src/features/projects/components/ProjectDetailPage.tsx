import { useState } from 'react'
import { useParams, useNavigate } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { cn } from '@/lib/utils'
import { useProject } from '../api/use-project'
import { useAnalysisJobs } from '@/features/analysis/api/use-analysis-jobs'
import { ProjectOverviewStats } from './ProjectOverviewStats'
import { ProjectExploreGrid } from './ProjectExploreGrid'
import { EnterpriseHint } from '@/features/editions/EnterpriseHint'
import { ProjectPulseColumn } from './ProjectPulseColumn'
import { ProjectPurgeNotice } from './ProjectPurgeNotice'
import { ProjectUnavailable } from './ProjectUnavailable'
import { useAuth } from '@/features/auth/hooks/use-auth'
import { useCanOnProject } from '../lib/use-can-manage-project'
import { analysisAllowed } from '../lib/purge-state'
import { StartAnalysisDialog } from '@/features/analysis/components/StartAnalysisDialog'
import { AnalysisHistory } from '@/features/analysis/components/AnalysisHistory'
import { Activity, Clock, ChevronDown, ChevronUp, AlertTriangle } from 'lucide-react'
import { hasWarnings, jobStatusTone } from '@/features/analysis/lib/job-status'


import { formatRelativeTime, formatDuration } from '@/lib/format-date'

/**
 * Project overview — a read-only answer to "what state is this project in".
 *
 * Everything that *configures* the project moved to /projects/:id/settings
 * (one URL per section), reached from the sidebar's Settings item — which is
 * gated on project_feature:settings:view, so the header deliberately carries
 * no second entry point. What stays here is the reading: how healthy the code
 * is, what it is made of, what the project knows about itself, what work is
 * running, and where to drill in.
 */
export default function ProjectDetailPage() {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const { data: project, isLoading, error } = useProject(id)
  const { data: jobsData } = useAnalysisJobs(id)
  const [analyzeOpen, setAnalyzeOpen] = useState(false)
  const [historyExpanded, setHistoryExpanded] = useState(false)
  const { isAdmin } = useAuth()
  const canOnProject = useCanOnProject()

  if (isLoading) {
    return (
      <div className="flex justify-center py-12">
        <LoadingSpinner size={32} />
      </div>
    )
  }

  if (error || !project) {
    return <ProjectUnavailable error={error} lastSeen={project} />
  }

  const jobs = jobsData?.jobs ?? []
  const recentJobs = jobs.slice(0, 3)
  const lastRunAt = jobs[0]?.started_at ?? null
  // The orchestrator refuses an analysis while a deletion is set or a clear runs (ADR-180).
  const canAnalyze = analysisAllowed(project)

  return (
    <div className="space-y-6 p-6">
      {/* Header — on a phone the actions wrap under the name, and a long name or a row of
          languages wraps instead of pushing Analyze off the screen. */}
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-3">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <h1 className="min-w-0 break-words text-2xl font-bold tracking-tight">{project.name}</h1>
            {project.languages?.map((lang) => (
              <Badge key={lang} variant="secondary">{lang}</Badge>
            ))}
          </div>
          {project.description && (
            <p className="text-muted-foreground">{project.description}</p>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <Button
            onClick={() => setAnalyzeOpen(true)}
            disabled={!canAnalyze}
            title={canAnalyze ? undefined : 'Not while the project is being deleted or cleared'}
          >
            <Activity className="mr-2 h-4 w-4" />
            Analyze
          </Button>
        </div>
      </div>

      <ProjectPurgeNotice
        project={project}
        canRetryDelete={isAdmin}
        canRetryClear={canOnProject(project, 'settings', 'edit')}
      />

      {/* State of the code (left) beside the project's pulse (right). */}
      {/* `min-w-0` on both columns: a grid track is `minmax(auto, 1fr)`, so
          without it the widest unbreakable child (an issue label, a branch
          name) stretches the track and the whole page scrolls sideways. */}
      <div className="grid gap-6 lg:grid-cols-3">
        <div className="min-w-0 space-y-6 lg:col-span-2">
          {id && (
            <ProjectOverviewStats
              projectId={id}
              onStartAnalysis={() => setAnalyzeOpen(true)}
            />
          )}
        </div>

        <ProjectPulseColumn project={project} />
      </div>

      {/* Recent Analysis section */}
      {recentJobs.length > 0 && (
        <Card>
          <CardHeader className="pb-3">
            <div className="flex items-center justify-between">
              <CardTitle className="text-base flex items-center gap-2">
                <Clock className="h-4 w-4" />
                Recent Analysis
                <span className="text-xs font-normal text-muted-foreground">
                  last run {formatRelativeTime(lastRunAt)}
                </span>
              </CardTitle>
              <Button
                variant="ghost"
                size="sm"
                className="text-xs"
                onClick={() => setHistoryExpanded(!historyExpanded)}
              >
                {historyExpanded ? 'Show less' : 'Show full history'}
                {historyExpanded
                  ? <ChevronUp className="ml-1 h-3 w-3" />
                  : <ChevronDown className="ml-1 h-3 w-3" />
                }
              </Button>
            </div>
          </CardHeader>
          <CardContent>
            {historyExpanded ? (
              /* Full analysis history table */
              id && (
                <AnalysisHistory
                  projectId={id}
                  onStartAnalysis={() => setAnalyzeOpen(true)}
                />
              )
            ) : (
              /* Compact view of last 3 analyses */
              <div className="space-y-2" data-testid="recent-analyses">
                {recentJobs.map((job) => (
                  <div
                    key={job.id}
                    className="flex items-center justify-between rounded-md border px-3 py-2 text-sm cursor-pointer hover:bg-accent/50 transition-colors"
                    onClick={() => navigate(`/projects/${id}/analysis/${job.id}`)}
                  >
                    <div className="flex items-center gap-3">
                      <Badge className={cn('text-[10px]', jobStatusTone(job))}>
                        {job.status}
                      </Badge>
                      {hasWarnings(job) && (
                        <span className="flex items-center gap-1 text-xs text-amber-700 dark:text-amber-400">
                          <AlertTriangle className="h-3 w-3" />
                          warnings
                        </span>
                      )}
                      <span className="text-muted-foreground">
                        {formatRelativeTime(job.started_at)}
                      </span>
                    </div>
                    <div className="flex items-center gap-3 text-muted-foreground">
                      <span className="text-xs">
                        {formatDuration(job.started_at, job.finished_at)}
                      </span>
                      <span className="text-xs tabular-nums">
                        {Math.round(job.progress * 100)}%
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </CardContent>
        </Card>
      )}

      {id && <ProjectExploreGrid projectId={id} />}

      {/* Where a paid build puts its Programs item among this project's pages (ADR-236, RM-7.6):
          the open build names what that page would give, on the page that reads the project. */}
      <EnterpriseHint place="programs" />

      <StartAnalysisDialog
        projectId={analyzeOpen ? project.id : null}
        open={analyzeOpen}
        onOpenChange={setAnalyzeOpen}
      />
    </div>
  )
}
