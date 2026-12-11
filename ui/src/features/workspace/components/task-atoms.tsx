import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'


// --------------------------------------------------------------------------- #
// Small presentation atoms for the task page's details block.                 #
// --------------------------------------------------------------------------- #


/** One labelled value. `mono` for identifiers (branch, commit, path). */
export function FactRow({
  label,
  value,
  muted,
  mono,
}: {
  label: string
  value: ReactNode
  muted?: boolean
  mono?: boolean
}) {
  return (
    <div className="grid grid-cols-[5.5rem_minmax(0,1fr)] items-baseline gap-x-3">
      <span className="text-xs text-muted-foreground">{label}</span>
      <span
        className={cn(
          'min-w-0 truncate text-sm',
          mono && 'font-mono text-xs',
          muted ? 'text-muted-foreground' : 'text-foreground',
        )}
      >
        {value}
      </span>
    </div>
  )
}


/** A titled group of FactRows. */
export function FactSlab({
  label,
  icon,
  children,
}: {
  label: string
  icon: ReactNode
  children: ReactNode
}) {
  return (
    <div className="min-w-0 space-y-2 rounded-lg border p-3">
      <div className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
        <span className="shrink-0">{icon}</span>
        <span>{label}</span>
      </div>
      <div className="space-y-1.5">{children}</div>
    </div>
  )
}


// VM status — the proto's known set plus `unknown` for a task whose vm_id no
// longer resolves.
export type VMStatusForDot =
  | 'online'
  | 'offline'
  | 'pending'
  | 'revoked'
  | 'unknown'


export function VMStatusDot({ status }: { status: VMStatusForDot }) {
  const cls =
    status === 'online'
      ? 'bg-emerald-500'
      : status === 'pending'
        ? 'bg-amber-500'
        : 'bg-muted-foreground/40'
  return (
    <span
      role="img"
      aria-label={`VM ${status}`}
      title={`VM ${status}`}
      className={cn('inline-block h-2 w-2 shrink-0 rounded-full', cls)}
    />
  )
}
