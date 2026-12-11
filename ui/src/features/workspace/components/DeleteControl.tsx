import { useState } from 'react'
import { Loader2, Trash2 } from 'lucide-react'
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
import { useDeleteTask } from '../api/use-tasks'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'


// --------------------------------------------------------------------------- #
// DeleteControl — destructive control with type-to-confirm modal.             #
// "delete" must be typed before the destructive button enables.               #
// --------------------------------------------------------------------------- #


export interface DeleteControlProps {
  taskId: string
  /** Human-readable label for the modal, e.g. ``project · branch``. */
  taskName: string
  onSuccess: () => void
  /** Optional class to size the trigger button. */
  triggerClassName?: string
}


export function DeleteControl({
  taskId,
  taskName,
  onSuccess,
  triggerClassName,
}: DeleteControlProps) {
  const [open, setOpen] = useState(false)
  const [typed, setTyped] = useState('')
  const del = useDeleteTask()

  // React 19's lint rule forbids setState-in-effect. Keep the
  // "reset on close" semantics by routing the close path through a
  // single handler that owns both flips (open → false + typed → '').
  const handleOpenChange = (next: boolean) => {
    setOpen(next)
    if (!next) setTyped('')
  }

  const canSubmit = typed === 'delete' && !del.isPending

  const handleDelete = async () => {
    try {
      await del.mutateAsync({ task_id: taskId })
      toast.success('Task deleted')
      onSuccess()
    } catch (err) {
      const msg = extractApiError(err, 'Unknown error')
      toast.error(`Could not delete: ${msg}`)
    }
  }

  const inputId = `delete-confirm-${taskId}`

  return (
    <>
      <Button
        variant="outline"
        size="sm"
        onClick={() => setOpen(true)}
        className={cn(
          'gap-1.5 border-destructive/40 text-destructive hover:bg-destructive/10 hover:text-destructive',
          triggerClassName,
        )}
      >
        <Trash2 className="h-3.5 w-3.5" />
        Delete
      </Button>
      <Dialog open={open} onOpenChange={handleOpenChange}>
        <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Delete this task forever?</DialogTitle>
            <DialogDescription>
              The task is removed from AI Council and its working clone on the VM
              is reclaimed automatically. This can't be undone.
            </DialogDescription>
          </DialogHeader>
          <div className="min-w-0 space-y-1 rounded-md border border-destructive/30 bg-destructive/5 p-3">
            <p className="truncate text-sm font-medium">{taskName}</p>
            <code className="block truncate font-mono text-xs text-muted-foreground">
              {taskId}
            </code>
          </div>
          <div className="space-y-2">
            <Label htmlFor={inputId}>
              Type <span className="font-mono text-destructive">delete</span> to confirm
            </Label>
            <Input
              id={inputId}
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
              placeholder="delete"
              className="font-mono"
              autoComplete="off"
              autoFocus
            />
          </div>
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setOpen(false)}
              disabled={del.isPending}
            >
              Cancel
            </Button>
            <Button
              variant="destructive"
              onClick={handleDelete}
              disabled={!canSubmit}
            >
              {del.isPending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Trash2 className="h-4 w-4" />
              )}
              Delete forever
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}


export default DeleteControl
