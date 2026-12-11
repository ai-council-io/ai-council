import { ChevronRight, Cpu, GitBranch, GitCommit, ServerCog } from 'lucide-react'
import { useWorkspaceStore } from '@/stores/workspace-store'
import { FactRow, FactSlab, VMStatusDot, type VMStatusForDot } from './task-atoms'
import { formatRelative } from '../lib/format-relative'
import { cn } from '@/lib/utils'


// --------------------------------------------------------------------------- #
// TaskInfoRow — "Details": the task's deeper metadata (VM, agent, base       #
// commit, stand path, timeline), collapsed by default. The collapsed line    #
// carries the at-a-glance summary and truncates on a narrow screen.          #
// --------------------------------------------------------------------------- #


const NOT_CLONED = 'Not cloned yet'


export interface TaskInfoRowProps {
  taskId: string
  vmLabel: string
  vmStatus: VMStatusForDot
  backendLabel: string
  branch: string
  baseCommit: string
  standPath: string
  createdAt: number
  updatedAt: number
}


export function TaskInfoRow({
  taskId,
  vmLabel,
  vmStatus,
  backendLabel,
  branch,
  baseCommit,
  standPath,
  createdAt,
  updatedAt,
}: TaskInfoRowProps) {
  const open = useWorkspaceStore((s) => s.taskInfoOpenByTaskId[taskId] === true)
  const setOpen = useWorkspaceStore((s) => s.setTaskInfoOpen)

  return (
    <section
      data-testid="task-info-row"
      data-state={open ? 'open' : 'collapsed'}
      className="shrink-0 border-b"
    >
      <button
        type="button"
        data-testid="task-info-toggle"
        aria-expanded={open}
        aria-controls={`task-info-body-${taskId}`}
        onClick={() => setOpen(taskId, !open)}
        className={cn(
          'flex w-full min-w-0 items-center gap-2 px-4 py-2 text-left text-xs text-muted-foreground transition-colors sm:px-6',
          'hover:bg-muted/50 hover:text-foreground',
          'outline-none focus-visible:ring-2 focus-visible:ring-ring',
        )}
      >
        <ChevronRight
          aria-hidden="true"
          className={cn('h-3.5 w-3.5 shrink-0 transition-transform', open && 'rotate-90')}
        />
        <span className="shrink-0 font-medium text-foreground">Details</span>
        {!open && (
          <span className="flex min-w-0 items-center gap-1.5 truncate">
            <VMStatusDot status={vmStatus} />
            <span className="truncate">{vmLabel}</span>
            <span aria-hidden="true">·</span>
            <span className="truncate">{backendLabel}</span>
            <span aria-hidden="true">·</span>
            <span className="shrink-0">updated {formatRelative(updatedAt)}</span>
          </span>
        )}
      </button>

      {open && (
        <div
          id={`task-info-body-${taskId}`}
          data-testid="task-info-body"
          className="space-y-3 px-4 pb-4 pt-1 sm:px-6"
        >
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <FactSlab label="Where it runs" icon={<ServerCog className="h-3.5 w-3.5" />}>
              <FactRow
                label="VM"
                value={
                  <span className="inline-flex items-center gap-2">
                    <VMStatusDot status={vmStatus} />
                    <span>{vmLabel}</span>
                  </span>
                }
                muted={vmStatus === 'revoked'}
              />
              <FactRow
                label="Agent"
                value={
                  <span className="inline-flex items-center gap-2">
                    <Cpu aria-hidden="true" className="h-3.5 w-3.5 text-muted-foreground" />
                    <span>{backendLabel}</span>
                  </span>
                }
              />
            </FactSlab>

            <FactSlab label="Working on" icon={<GitBranch className="h-3.5 w-3.5" />}>
              <FactRow label="Branch" value={branch} mono />
              <FactRow
                label="Base commit"
                value={
                  <span className="inline-flex items-center gap-2">
                    <GitCommit aria-hidden="true" className="h-3.5 w-3.5 text-muted-foreground" />
                    <span>{baseCommit ? baseCommit.slice(0, 12) : NOT_CLONED}</span>
                  </span>
                }
                mono={Boolean(baseCommit)}
                muted={!baseCommit}
              />
            </FactSlab>
          </div>

          <div className="space-y-1">
            <p className="text-xs font-medium text-muted-foreground">Stand path</p>
            <code
              className={cn(
                'block break-all rounded-md bg-muted px-3 py-2 font-mono text-xs',
                !standPath && 'text-muted-foreground',
              )}
            >
              {standPath || NOT_CLONED}
            </code>
          </div>

          <div className="max-w-md space-y-1.5 rounded-lg border p-3">
            <FactRow label="Created" value={formatRelative(createdAt)} />
            <FactRow label="Updated" value={formatRelative(updatedAt)} />
          </div>
        </div>
      )}
    </section>
  )
}


export default TaskInfoRow
