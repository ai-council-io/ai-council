import * as React from 'react'
import { useNavigate } from 'react-router'
import { ShieldAlert, Trash2 } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import type { Project } from '@/types/api'
import { useDeleteProject } from '../api/use-delete-project'
import { purgeState } from '../lib/purge-state'
import { DeleteProjectDialog } from './DeleteProjectDialog'

export interface ProjectDangerZoneProps {
  project: Pick<Project, 'id' | 'name' | 'purge'>
}

/**
 * "Danger Zone" block — render at the bottom of the project settings for admin users only.
 * Visually separated from routine work so deletion is never an accidental neighbour of it.
 *
 * Wraps `DeleteProjectDialog` for the type-to-confirm step and the `useDeleteProject` mutation.
 * The answer is 202 (ADR-180): the deletion runs in the background, the project leaves every
 * list but the dashboard's, and it goes when the last step is done. A stopped deletion is asked
 * for again from here or from the notice on the project.
 */
export function ProjectDangerZone({ project }: ProjectDangerZoneProps) {
  const navigate = useNavigate()
  const [open, setOpen] = React.useState(false)
  const deleteProject = useDeleteProject()
  const deleting = purgeState(project) === 'deleting'

  const handleConfirm = (confirmName: string) => {
    deleteProject.mutate(
      { projectId: project.id, confirmName },
      {
        onSuccess: () => {
          toast.success(`Deleting ${project.name}`, {
            description:
              'Its knowledge and conventions are archived first; it leaves the project list ' +
              'when every step is done.',
          })
          setOpen(false)
          // The sidebar lets go of a project on its way out by itself (DashboardLayout).
          navigate('/')
        },
        onError: (err) => {
          toast.error(extractApiError(err, 'Could not start the deletion'))
        },
      },
    )
  }

  return (
    <section
      aria-labelledby="danger-zone-heading"
      className={cn(
        'relative overflow-hidden rounded-lg border border-destructive/30',
        'bg-destructive/[0.03]',
      )}
    >
      {/* Same hairline accent the dialog uses, ties the two together. */}
      <div className="h-px w-full bg-gradient-to-r from-destructive/60 via-destructive/30 to-transparent" />

      <div className="flex flex-col gap-4 p-5 sm:flex-row sm:items-center sm:justify-between sm:gap-6">
        <div className="flex items-start gap-3">
          <div className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-destructive/10 text-destructive ring-1 ring-destructive/25">
            <ShieldAlert className="h-4.5 w-4.5" strokeWidth={2.25} />
          </div>
          <div className="space-y-1.5">
            <h2
              id="danger-zone-heading"
              className="text-[10px] font-semibold uppercase tracking-[0.18em] text-destructive/80"
            >
              Danger Zone
            </h2>
            <p className="text-sm text-foreground">
              Permanently delete{' '}
              <span className="font-mono text-[12.5px]">{project.name}</span>: its record,
              analysis data, clones and roles.
            </p>
            <p className="text-xs text-muted-foreground">
              Its knowledge and conventions are archived first and stay downloadable from System
              Health. The rest cannot be undone. Admin only.
            </p>
          </div>
        </div>

        <Button
          variant="destructive"
          size="sm"
          onClick={() => setOpen(true)}
          disabled={deleteProject.isPending || deleting}
          className="self-start sm:self-auto"
        >
          <Trash2 className="mr-2 h-4 w-4" />
          {deleteProject.isPending || deleting ? 'Deleting…' : 'Delete project'}
        </Button>
      </div>

      <DeleteProjectDialog
        open={open}
        onOpenChange={(next) => {
          // Block close while the mutation is in-flight to avoid a phantom
          // open dialog after navigation.
          if (deleteProject.isPending && !next) return
          setOpen(next)
        }}
        projectName={project.name}
        isPending={deleteProject.isPending}
        onConfirm={handleConfirm}
      />
    </section>
  )
}
