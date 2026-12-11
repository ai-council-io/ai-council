import { AlertTriangle, RotateCw } from 'lucide-react'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import type { Project } from '@/types/api'
import { useClearProjectData } from '../api/use-clear-project-data'
import { useDeleteProject } from '../api/use-delete-project'
import { purgeState, type PurgeState } from '../lib/purge-state'

interface ProjectPurgeNoticeProps {
  project: Project
  /** Deletion is admin-only; a stopped one is resumed by the same people. */
  canRetryDelete: boolean
  /** Clearing is owner-or-admin. */
  canRetryClear: boolean
}

interface Copy {
  title: string
  body: string
  tone: 'destructive' | 'amber'
  running: boolean
}

const COPY: Record<Exclude<PurgeState, 'none'>, Copy> = {
  deleting: {
    title: 'This project is being deleted',
    body:
      'Its knowledge and conventions are archived before anything is removed — an admin can ' +
      'download them from System Health. The graph, search index, files and roles go step by ' +
      'step and the record last; then it leaves the project list.',
    tone: 'destructive',
    running: true,
  },
  'delete-stopped': {
    title: 'Deletion stopped',
    body:
      'The project stays until every step is done. Asking again resumes where it stopped; ' +
      'nothing is deleted twice.',
    tone: 'destructive',
    running: false,
  },
  clearing: {
    title: 'Clearing analysis data',
    body:
      'What the analysis built is being removed. Knowledge, conventions, review verdicts and ' +
      'repositories stay.',
    tone: 'amber',
    running: true,
  },
  'clear-stopped': {
    title: 'Clear stopped',
    body:
      'Knowledge, conventions and repositories are untouched. Asking again resumes where it ' +
      'stopped.',
    tone: 'amber',
    running: false,
  },
}

const TONE = {
  destructive: {
    rail: 'border-destructive/60 bg-destructive/[0.04]',
    dot: 'bg-destructive',
    icon: 'text-destructive',
  },
  amber: {
    rail: 'border-amber-500/70 bg-amber-500/[0.05]',
    dot: 'bg-amber-500',
    icon: 'text-amber-500',
  },
} as const

/**
 * Where a project's deletion or clear stands (ADR-180), where the project is read.
 *
 * Both run in the background now, so the project itself has to say it is going away — and, when a
 * step ran out, why, in the server's words, with the one action that continues it.
 */
export function ProjectPurgeNotice({
  project,
  canRetryDelete,
  canRetryClear,
}: ProjectPurgeNoticeProps) {
  const deleteProject = useDeleteProject()
  const clearData = useClearProjectData()
  const state = purgeState(project)
  if (state === 'none') return null

  const copy = COPY[state]
  const tone = TONE[copy.tone]
  const error = project.purge?.error ?? null
  const retry =
    state === 'delete-stopped' && canRetryDelete
      ? {
          label: 'Retry deletion',
          pending: deleteProject.isPending,
          run: () =>
            deleteProject.mutate(
              // The name was confirmed when the deletion was asked for; this continues it.
              { projectId: project.id, confirmName: project.name },
              {
                onSuccess: () => toast.success(`Deleting ${project.name} again`),
                onError: (err) => toast.error(extractApiError(err, 'Could not resume the deletion')),
              },
            ),
        }
      : state === 'clear-stopped' && canRetryClear
        ? {
            label: 'Retry clear',
            pending: clearData.isPending,
            run: () =>
              clearData.mutate(project.id, {
                onSuccess: () => toast.success('Clearing analysis data again'),
                onError: (err) => toast.error(extractApiError(err, 'Could not resume the clear')),
              }),
          }
        : null
  const nobodyHereMayRetry = state === 'delete-stopped' && !canRetryDelete

  return (
    <div
      role="status"
      className={cn('rounded-md border-l-2 px-4 py-3', tone.rail)}
      data-testid="purge-notice"
    >
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start">
        <div className="flex min-w-0 flex-1 items-start gap-3">
          {copy.running ? (
            <span className="relative mt-1.5 flex h-2 w-2 shrink-0" aria-hidden>
              <span
                className={cn(
                  'absolute inline-flex h-full w-full animate-ping rounded-full opacity-60 motion-reduce:animate-none',
                  tone.dot,
                )}
              />
              <span className={cn('relative inline-flex h-2 w-2 rounded-full', tone.dot)} />
            </span>
          ) : (
            <AlertTriangle className={cn('mt-0.5 h-4 w-4 shrink-0', tone.icon)} aria-hidden />
          )}
          <div className="min-w-0 space-y-1">
            <p className="text-sm font-medium text-foreground">{copy.title}</p>
            <p className="text-sm text-muted-foreground">{copy.body}</p>
            {error && (
              <p
                className="break-words font-mono text-xs text-foreground/80"
                data-testid="purge-notice-error"
              >
                {error}
              </p>
            )}
            {nobodyHereMayRetry && (
              <p className="text-xs text-muted-foreground">An admin can resume it.</p>
            )}
          </div>
        </div>
        {retry && (
          <Button
            variant="outline"
            size="sm"
            className="shrink-0 self-start"
            disabled={retry.pending}
            onClick={retry.run}
          >
            <RotateCw className={cn('mr-2 h-3.5 w-3.5', retry.pending && 'animate-spin')} />
            {retry.label}
          </Button>
        )}
      </div>
    </div>
  )
}
