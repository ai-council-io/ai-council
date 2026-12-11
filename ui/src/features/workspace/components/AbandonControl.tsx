import { useState } from 'react'
import { Ban, Loader2 } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { useAbandonTask } from '../api/use-tasks'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'


// --------------------------------------------------------------------------- #
// AbandonControl — inline-confirm "abandon task" button.                      #
// First click flips into a small confirm strip; second click fires the        #
// mutation. Stays inline so the operator can dismiss the prompt without       #
// hunting for a modal close.                                                   #
// --------------------------------------------------------------------------- #


export interface AbandonControlProps {
  taskId: string
  onSuccess: () => void
  /** Optional class to size the trigger. Useful when embedding in a popover
   *  menu where the trigger should fill its row. */
  triggerClassName?: string
}


export function AbandonControl({
  taskId,
  onSuccess,
  triggerClassName,
}: AbandonControlProps) {
  const [confirming, setConfirming] = useState(false)
  const abandon = useAbandonTask()

  const handleAbandon = async () => {
    try {
      await abandon.mutateAsync({ task_id: taskId })
      toast.success('Task abandoned')
      onSuccess()
    } catch (err) {
      const msg = extractApiError(err, 'Unknown error')
      toast.error(`Could not abandon: ${msg}`)
    } finally {
      setConfirming(false)
    }
  }

  if (!confirming) {
    return (
      <Button
        variant="outline"
        size="sm"
        onClick={() => setConfirming(true)}
        className={cn('gap-1.5', triggerClassName)}
      >
        <Ban className="h-3.5 w-3.5" />
        Abandon
      </Button>
    )
  }
  return (
    <div className="space-y-2 rounded-md border border-amber-500/40 bg-amber-500/10 p-2">
      <p className="text-sm font-medium text-amber-800 dark:text-amber-300">
        Abandon this task?
      </p>
      <p className="text-xs text-muted-foreground">
        It moves to Abandoned for good; its chat and changes stay viewable.
      </p>
      <div className="flex items-center justify-end gap-2">
        <Button
          variant="ghost"
          size="sm"
          onClick={() => setConfirming(false)}
          disabled={abandon.isPending}
          className="h-7"
        >
          Cancel
        </Button>
        <Button
          size="sm"
          onClick={handleAbandon}
          disabled={abandon.isPending}
          className="h-7"
        >
          {abandon.isPending && <Loader2 className="h-3 w-3 animate-spin" />}
          Yes, abandon
        </Button>
      </div>
    </div>
  )
}


export default AbandonControl
