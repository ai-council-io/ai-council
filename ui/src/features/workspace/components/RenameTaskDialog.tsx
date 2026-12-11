import { useState } from 'react'
import { Loader2, Pencil } from 'lucide-react'
import { toast } from 'sonner'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { useRenameTask } from '../api/use-tasks'
import { extractApiError } from '@/lib/api-errors'


// --------------------------------------------------------------------------- #
// RenameTaskDialog — small modal that sets / replaces a task's user-editable #
// name. Same dialog shape for both "first time naming" and "rename": one     #
// input, Save / Cancel.                                                       #
//                                                                             #
// Validation:                                                                 #
//   • trim → 1..200 chars                                                    #
//   • Save disabled when empty or unchanged from the current name             #
//   • Esc / clickout / Cancel — no-op                                        #
//                                                                             #
// State pattern: the body lives in an inner component that mounts only when  #
// the Dialog is open. That way the `useState` initializer captures the      #
// current name ON open (every fresh open gets a fresh draft), without       #
// reaching for a setState-in-useEffect hack that the React 19 hooks rule    #
// flags as a foot-gun.                                                       #
// --------------------------------------------------------------------------- #


export interface RenameTaskDialogProps {
  taskId: string
  /** Current name from the task row, or `null` when the task is unnamed
   *  — UI seeds the input with empty string in that case. */
  currentName: string | null
  open: boolean
  onOpenChange: (open: boolean) => void
}


export function RenameTaskDialog({
  taskId,
  currentName,
  open,
  onOpenChange,
}: RenameTaskDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        data-testid="rename-task-dialog"
        className="sm:max-w-md"
      >
        {open && (
          <RenameTaskDialogBody
            taskId={taskId}
            currentName={currentName}
            onClose={() => onOpenChange(false)}
          />
        )}
      </DialogContent>
    </Dialog>
  )
}


function RenameTaskDialogBody({
  taskId,
  currentName,
  onClose,
}: {
  taskId: string
  currentName: string | null
  onClose: () => void
}) {
  // Mount-time initializer — fresh draft for each fresh open. The body
  // unmounts when the dialog closes, so this re-runs on the next open.
  const [draft, setDraft] = useState<string>(currentName ?? '')
  const rename = useRenameTask()

  const trimmed = draft.trim()
  const canSubmit =
    trimmed.length >= 1 &&
    trimmed.length <= 200 &&
    trimmed !== (currentName ?? '') &&
    !rename.isPending

  async function handleSave() {
    if (!canSubmit) return
    try {
      await rename.mutateAsync({ task_id: taskId, name: trimmed })
      toast.success('Task renamed')
      onClose()
    } catch (err) {
      const msg = extractApiError(err, 'Unknown error')
      toast.error(`Could not rename: ${msg}`)
    }
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle className="flex items-center gap-2">
          <Pencil className="h-4 w-4 text-muted-foreground" />
          {currentName ? 'Rename task' : 'Name this task'}
        </DialogTitle>
        <DialogDescription>
          A name tells several tasks on the same branch apart.
        </DialogDescription>
      </DialogHeader>
      <div className="space-y-2">
        <Label htmlFor={`rename-task-${taskId}`}>Name</Label>
        <Input
          id={`rename-task-${taskId}`}
          data-testid="rename-task-input"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault()
              void handleSave()
            }
          }}
          placeholder="e.g. Add OAuth login"
          maxLength={200}
          autoFocus
        />
        <div className="text-right text-xs tabular-nums text-muted-foreground">
          {trimmed.length}/200
        </div>
      </div>
      <DialogFooter>
        <Button
          variant="outline"
          onClick={onClose}
          disabled={rename.isPending}
        >
          Cancel
        </Button>
        <Button
          data-testid="rename-task-save"
          onClick={handleSave}
          disabled={!canSubmit}
        >
          {rename.isPending ? <Loader2 className="animate-spin" /> : null}
          Save
        </Button>
      </DialogFooter>
    </>
  )
}


export default RenameTaskDialog
