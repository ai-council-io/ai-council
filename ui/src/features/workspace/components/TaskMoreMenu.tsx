import { useState } from 'react'
import { MoreHorizontal, Pencil, RefreshCw } from 'lucide-react'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { AbandonControl } from './AbandonControl'
import { DeleteControl } from './DeleteControl'
import { RenameTaskDialog } from './RenameTaskDialog'
import { Button } from '@/components/ui/button'


// --------------------------------------------------------------------------- #
// TaskMoreMenu — the single "⋯" trigger that fans out to the rare-but-        #
// must-not-lose actions:                                                      #
//   • rename (always — first-time naming and re-naming share one path)       #
//   • abandon (non-terminal)                                                  #
//   • delete (terminal)                                                       #
//   • retry-connection (when the workspace WS dropped fatally)                #
//                                                                             #
// Items wrap AbandonControl / DeleteControl so the inline-confirm and        #
// type-to-confirm flows ride along unchanged. We `preventDefault()` on each  #
// item's `onSelect` so the dropdown stays open while the in-place confirm is #
// active — closing it mid-flight would discard the operator's intent.        #
// --------------------------------------------------------------------------- #


export interface TaskMoreMenuProps {
  taskId: string
  /** Human-readable label for delete modal: ``project · branch``. */
  taskName: string
  /** Current user-editable task name (or null when unnamed). Seeds the
   *  rename dialog so the operator edits an existing value rather than
   *  retyping it from scratch. */
  currentName: string | null
  /** True when the task is in a terminal state (archived/abandoned/deleted)
   *  — controls whether `delete` (terminal-only) or `abandon`
   *  (non-terminal-only) is the surfaced destructive action. */
  isTerminal: boolean
  /** Optional reconnect callback — when the workspace WS hit a fatal error
   *  and the user can manually retry. Pass `undefined` to hide the item. */
  onRetryConnection?: () => void
  /** Bubbled up from AbandonControl / DeleteControl on success — caller
   *  uses this to navigate / clean up tabs. */
  onAfterAbandon: () => void
  onAfterDelete: () => void
}


export function TaskMoreMenu({
  taskId,
  taskName,
  currentName,
  isTerminal,
  onRetryConnection,
  onAfterAbandon,
  onAfterDelete,
}: TaskMoreMenuProps) {
  const [renameOpen, setRenameOpen] = useState(false)

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            variant="ghost"
            size="icon"
            data-testid="task-more-menu-trigger"
            aria-label="More actions"
            className="h-8 w-8 shrink-0 data-[state=open]:bg-muted"
          >
            <MoreHorizontal className="h-4 w-4" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" sideOffset={6} className="w-60">
          <DropdownMenuLabel>Task</DropdownMenuLabel>
          <DropdownMenuItem
            data-testid="task-more-rename"
            onSelect={(e) => {
              e.preventDefault()
              setRenameOpen(true)
            }}
            className="gap-2"
          >
            <Pencil className="h-4 w-4 shrink-0" />
            {currentName ? 'Rename' : 'Set name'}
          </DropdownMenuItem>

          {onRetryConnection && (
            <DropdownMenuItem
              data-testid="task-more-retry-connection"
              onSelect={(e) => {
                e.preventDefault()
                onRetryConnection()
              }}
              className="gap-2"
            >
              <RefreshCw className="h-4 w-4 shrink-0" />
              Reconnect chat
            </DropdownMenuItem>
          )}

          <DropdownMenuSeparator />

          {!isTerminal && (
            <DropdownMenuItem
              data-testid="task-more-abandon"
              onSelect={(e) => e.preventDefault()}
              className="p-0 focus:bg-transparent"
            >
              <div className="w-full p-1">
                <AbandonControl
                  taskId={taskId}
                  onSuccess={onAfterAbandon}
                  triggerClassName="w-full justify-start"
                />
              </div>
            </DropdownMenuItem>
          )}

          {isTerminal && (
            <DropdownMenuItem
              data-testid="task-more-delete"
              onSelect={(e) => e.preventDefault()}
              className="p-0 focus:bg-transparent"
            >
              <div className="w-full p-1">
                <DeleteControl
                  taskId={taskId}
                  taskName={taskName}
                  onSuccess={onAfterDelete}
                  triggerClassName="w-full justify-start"
                />
              </div>
            </DropdownMenuItem>
          )}
        </DropdownMenuContent>
      </DropdownMenu>

      <RenameTaskDialog
        taskId={taskId}
        currentName={currentName}
        open={renameOpen}
        onOpenChange={setRenameOpen}
      />
    </>
  )
}


export default TaskMoreMenu
