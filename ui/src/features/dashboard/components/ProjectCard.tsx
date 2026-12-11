import { Link } from 'react-router'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/utils'
import { describeRepositories } from '@/lib/project-summary'
import type { Project } from '@/types/api'
import { useHealthScore } from '@/features/projects/api/use-health-score'
import { purgeState, type PurgeState } from '@/features/projects/lib/purge-state'
import { AlertTriangle, FolderGit2, HeartPulse, UserX } from 'lucide-react'

const SCORE_BADGE_COLORS: Record<string, string> = {
  green: 'bg-green-500/10 text-green-600 border-green-500/20',
  yellow: 'bg-amber-500/10 text-amber-600 border-amber-500/20',
  red: 'bg-red-500/10 text-red-600 border-red-500/20',
}

/** How each purge state reads on a card (ADR-180). A running one pulses; a stopped one names
 *  itself and puts the server's reason under the description, where it is read without a hover. */
const PURGE_BADGE: Record<Exclude<PurgeState, 'none'>, { label: string; tone: string; dot: string }> = {
  deleting: {
    label: 'deleting',
    tone: 'border-destructive/30 bg-destructive/10 text-destructive',
    dot: 'bg-destructive',
  },
  'delete-stopped': {
    label: 'deletion stopped',
    tone: 'border-destructive/30 bg-destructive/10 text-destructive',
    dot: '',
  },
  clearing: {
    label: 'clearing',
    tone: 'border-amber-500/30 bg-amber-500/10 text-amber-600',
    dot: 'bg-amber-500',
  },
  'clear-stopped': {
    label: 'clear stopped',
    tone: 'border-amber-500/30 bg-amber-500/10 text-amber-600',
    dot: '',
  },
}

function PurgeBadge({ state }: { state: Exclude<PurgeState, 'none'> }) {
  const badge = PURGE_BADGE[state]
  return (
    <Badge
      variant="outline"
      className={cn('shrink-0 gap-1 text-[10px] font-semibold', badge.tone)}
      data-testid="purge-badge"
    >
      {badge.dot ? (
        <span className="relative flex h-1.5 w-1.5" aria-hidden>
          <span
            className={cn(
              'absolute inline-flex h-full w-full animate-ping rounded-full opacity-60 motion-reduce:animate-none',
              badge.dot,
            )}
          />
          <span className={cn('relative inline-flex h-1.5 w-1.5 rounded-full', badge.dot)} />
        </span>
      ) : (
        <AlertTriangle className="h-3 w-3" aria-hidden />
      )}
      {badge.label}
    </Badge>
  )
}

interface ProjectCardProps {
  project: Project
}

export function ProjectCard({ project }: ProjectCardProps) {
  // Asked directly. It was gated on `project.status === 'completed'`, a value the gateway never
  // sent (it invented "active"), so the badge never showed on any card.
  const { data: healthData } = useHealthScore(project.id)
  const healthScore = typeof healthData?.score === 'number' ? healthData.score : null
  const repoSummary = describeRepositories(project.repositories)
  // ADR-041 / M6: an ownerless project no longer runs background sweeps.
  // Surface it so an admin knows to reassign an owner.
  const ownerless = !project.owner_id
  const purge = purgeState(project)
  const purgeReason = project.purge?.error || null

  return (
    <Link
      to={`/projects/${project.id}`}
      aria-label={`Open project ${project.name}`}
      className="group block rounded-xl focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
    >
      <Card
        className={cn(
          'h-full transition-shadow group-hover:shadow-md',
          // A project on its way out recedes; a stopped deletion does not — it wants attention.
          purge === 'deleting' && 'opacity-70',
        )}
      >
        <CardHeader className="pb-3">
          <div className="flex items-start justify-between">
            <div className="space-y-1 min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <CardTitle className="text-base truncate">{project.name}</CardTitle>
                <div className="ml-auto flex shrink-0 items-center gap-1">
                  {purge !== 'none' && <PurgeBadge state={purge} />}
                  {ownerless && (
                    <Badge
                      variant="outline"
                      className="shrink-0 gap-1 border-amber-500/30 bg-amber-500/10 text-[10px] font-semibold text-amber-600"
                      data-testid="no-owner-badge"
                      title="This project has no owner — background analysis and commit polling are paused until an admin reassigns it"
                    >
                      <UserX className="h-3 w-3" />
                      no owner
                    </Badge>
                  )}
                  {healthData && healthScore !== null && (
                    <Badge
                      variant="outline"
                      className={cn(
                        'shrink-0 gap-1 text-[10px] font-semibold tabular-nums',
                        SCORE_BADGE_COLORS[healthData.color ?? ''] ?? SCORE_BADGE_COLORS.yellow,
                      )}
                      data-testid="health-badge"
                    >
                      <HeartPulse className="h-3 w-3" />
                      {healthScore.toFixed(1)}
                    </Badge>
                  )}
                </div>
              </div>
              <CardDescription className="line-clamp-2">
                {project.description || 'No description'}
              </CardDescription>
              {purgeReason && (
                <p
                  className={cn(
                    'line-clamp-2 break-words text-xs',
                    purge === 'delete-stopped' ? 'text-destructive' : 'text-amber-600',
                  )}
                  data-testid="purge-reason"
                  title={purgeReason}
                >
                  {purgeReason}
                </p>
              )}
              {repoSummary && (
                <p
                  className="flex items-center gap-1 text-xs text-muted-foreground"
                  data-testid="repo-summary"
                >
                  <FolderGit2 className="h-3 w-3 shrink-0" />
                  {repoSummary}
                </p>
              )}
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          {/* Language badges */}
          <div className="flex items-center gap-2 flex-wrap">
            {project.languages?.map((lang) => (
              <Badge key={lang} variant="secondary" className="text-[10px]">
                {lang}
              </Badge>
            ))}
          </div>
        </CardContent>
      </Card>
    </Link>
  )
}
