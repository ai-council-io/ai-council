import type { ReactNode } from 'react'
import { Eye } from 'lucide-react'
import { cn } from '@/lib/utils'

/**
 * The one line a screen shows where the reader can see what they may not change
 * (ADR-120): "You can see these settings. Changing them needs Project Settings ·
 * Edit." Name the grant with `grantLabel` — the matrix's own words — so the member
 * asks for the cell an administrator will find, not for "access".
 *
 * Quiet on purpose: muted, an eye, no warning colour and no `alert` role. Nothing
 * failed; the reader holds a narrower role, and a warning would read as a fault
 * to report. It takes the place of the missing controls without moving the page:
 * put it where the controls would have been.
 */
export function PermissionNote({
  children,
  testId = 'permission-note',
  className,
}: Readonly<{
  children: ReactNode
  testId?: string
  className?: string
}>) {
  return (
    <div
      role="note"
      data-testid={testId}
      className={cn('flex items-start gap-2.5 rounded-lg border bg-muted/40 px-4 py-3', className)}
    >
      <Eye aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
      <p className="text-sm text-muted-foreground">{children}</p>
    </div>
  )
}

/** A grant's name inside a note, set apart from the sentence around it. */
export function GrantName({ children }: Readonly<{ children: ReactNode }>) {
  return <span className="font-medium text-foreground">{children}</span>
}
