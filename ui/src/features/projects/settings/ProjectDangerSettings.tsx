import { useState } from 'react'
import { Eraser } from 'lucide-react'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { useAuth } from '@/features/auth/hooks/use-auth'
import { extractApiError } from '@/lib/api-errors'
import { useClearProjectData } from '../api/use-clear-project-data'
import { ProjectDangerZone } from '../components/ProjectDangerZone'
import { ProjectPurgeNotice } from '../components/ProjectPurgeNotice'
import { purgeState } from '../lib/purge-state'
import { ClearDataSummary } from './ClearDataSummary'
import { useProjectSettingsContext } from './use-settings-context'

/**
 * The two irreversible operations, on one screen and away from routine work.
 *
 * "Clear data" used to sit in the project header next to Analyze — one slip
 * from wiping the graph. Deletion stays admin-only and keeps its
 * type-to-confirm dialog.
 *
 * Both run in the background (ADR-180): the request answers at once, the project says how the
 * work is going (the notice at the top), and a finished clear leaves its receipt on the card.
 */
export default function ProjectDangerSettings() {
  const { project, canManage } = useProjectSettingsContext()
  const { isAdmin } = useAuth()
  const [clearOpen, setClearOpen] = useState(false)
  const clearData = useClearProjectData()

  // Neither operation is available to a viewer: clearing is owner-or-admin,
  // deletion is admin-only. The layout's read-only notice already says why.
  if (!canManage && !isAdmin) return null

  const state = purgeState(project)
  // The orchestrator refuses a clear while another purge holds the project, except one that
  // stopped: asking again is how a stopped clear resumes.
  const clearBlocked = state === 'clearing' || state === 'deleting' || state === 'delete-stopped'

  return (
    <>
      <ProjectPurgeNotice
        project={project}
        canRetryDelete={isAdmin}
        canRetryClear={canManage || isAdmin}
      />

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <Eraser className="h-4 w-4" />
            Clear analysis data
          </CardTitle>
          <CardDescription>
            Removes what the analysis built for this project: the graph it marked as its own and
            the code, architecture and quality search. Knowledge, conventions, review verdicts and
            repositories stay. Re-analyze to rebuild.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <Button
            variant="outline"
            onClick={() => setClearOpen(true)}
            disabled={clearBlocked || clearData.isPending}
            data-testid="clear-data-open"
          >
            {state === 'clearing' ? 'Clearing…' : 'Clear data'}
          </Button>
          {/*
            The receipt stays on the card, read from the project. Putting it in a toast would be
            the defect it replaced one step along: a few seconds to read the only numbers that say
            what an irreversible purge did, and that what people wrote was kept.
          */}
          {project.last_clear && <ClearDataSummary outcome={project.last_clear} />}
        </CardContent>
      </Card>

      {isAdmin && <ProjectDangerZone project={project} />}

      <Dialog open={clearOpen} onOpenChange={setClearOpen}>
        <DialogContent restoreOpenerFocus>
          <DialogHeader>
            <DialogTitle>Clear project data</DialogTitle>
            <DialogDescription>
              This removes the graph and search the analysis built for{' '}
              <strong className="wrap-anywhere">{project.name}</strong>. Knowledge, conventions, review verdicts and
              repositories stay. It runs in the background; this page shows what it removed and
              kept when it finishes. Re-analyze to rebuild.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setClearOpen(false)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              disabled={clearData.isPending}
              onClick={() => {
                clearData.mutate(project.id, {
                  onSuccess: () => {
                    setClearOpen(false)
                    toast.success('Clearing analysis data')
                  },
                  onError: (err) => toast.error(extractApiError(err, 'Could not start the clear')),
                })
              }}
            >
              {clearData.isPending ? 'Asking…' : 'Clear all data'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
