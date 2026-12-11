import { Badge } from '@/components/ui/badge'
import { Tooltip, TooltipTrigger, TooltipContent } from '@/components/ui/tooltip'
import { Trash2 } from 'lucide-react'

/**
 * Marks a convention an operator deleted.
 *
 * Deliberately not the same as `retired` or `disabled`, because the three call
 * for different actions. Retired is policy: turning it back on is undone on the
 * next start. Disabled is a plain toggle. Deleted is a person's decision that
 * sticks until another person reverses it — and it can be reversed, which is the
 * part a reader cannot guess from a greyed-out row.
 *
 * Tinted with `destructive` rather than `muted` so the removal reads at a glance
 * without shouting: this is an archive state, not an error.
 */
export function DeletedBadge() {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Badge variant="secondary" className="gap-1 border-destructive/25 bg-destructive/5 text-destructive">
          <Trash2 className="h-3 w-3" />
          deleted
        </Badge>
      </TooltipTrigger>
      <TooltipContent>Deleted by a person. Reaches nobody, and can be restored.</TooltipContent>
    </Tooltip>
  )
}

interface DeletedNoticeProps {
  deletedAt: string
  /** Display name of whoever deleted it; the raw id is not worth showing. */
  deletedByName?: string
}

/** Explains a deleted convention: it is not delivered, and restoring it sticks. */
export function DeletedNotice({ deletedAt, deletedByName }: DeletedNoticeProps) {
  const when = formatWhen(deletedAt)

  return (
    <div className="rounded-md border border-destructive/25 bg-destructive/5 px-3 py-2 text-xs">
      <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
        <Trash2 className="h-3.5 w-3.5 shrink-0 text-destructive" />
        <span className="font-medium text-foreground">
          Deleted{when ? ` ${when}` : ''}
          {deletedByName ? ` by ${deletedByName}` : ''}
        </span>
      </div>
      <p className="mt-1 text-muted-foreground">
        It reaches nobody while it is deleted. Its bindings were kept, so restoring brings it
        back exactly as it was — and unlike a retired rule, it stays restored.
      </p>
    </div>
  )
}

/** ISO timestamp to something a person reads, or '' when unparseable. */
function formatWhen(iso: string): string {
  const at = new Date(iso)
  if (Number.isNaN(at.getTime())) return ''
  return `on ${at.toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  })}`
}
