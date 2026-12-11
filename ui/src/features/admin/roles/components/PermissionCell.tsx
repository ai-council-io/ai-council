import { Check, Minus, X } from 'lucide-react'
import { cn } from '@/lib/utils'
import type { CellState } from '../api/use-role-permissions'

function labelOf(state: CellState): string {
  if (state === 1) return 'Allow'
  if (state === 0) return 'Deny'
  return 'Not set'
}

/**
 * One cell of a grant table — a role's permission matrix, a machine's role grants. Without
 * `onCycle` it only shows the grant.
 */
export function PermissionCell({
  state,
  onCycle,
}: Readonly<{
  state: CellState
  onCycle?: () => void
}>) {
  const label = labelOf(state)
  const readOnly = onCycle === undefined
  return (
    <button
      type="button"
      disabled={readOnly}
      onClick={onCycle}
      title={readOnly ? label : `${label} — click to change`}
      aria-label={label}
      className={cn(
        'flex h-7 w-7 items-center justify-center rounded-md border transition-colors',
        readOnly ? 'cursor-default opacity-70' : 'hover:bg-muted',
        state === 1 && 'border-emerald-500/40 bg-emerald-500/10',
        state === 0 && 'border-destructive/40 bg-destructive/10',
        state === null && 'border-border/60',
      )}
    >
      {state === 1 && <Check className="h-4 w-4 text-emerald-500" />}
      {state === 0 && <X className="h-4 w-4 text-destructive" />}
      {state === null && <Minus className="h-4 w-4 text-muted-foreground/40" />}
    </button>
  )
}
