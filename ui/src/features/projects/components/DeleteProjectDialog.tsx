import * as React from 'react'
import { ShieldAlert, Check } from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'

export interface DeleteProjectDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  projectName: string
  isPending?: boolean
  onConfirm: (confirmName: string) => void
}

/**
 * Type-to-confirm destructive dialog.
 *
 * Continuation of the visual language from `confirm-dialog.tsx` — same
 * gradient top strip and ringed icon avatar — but with a substantial
 * type-to-confirm input region instead of a passive `itemName` display.
 *
 * Defense-in-depth on the UI side:
 * 1. Confirm button is disabled until `value === projectName` (case-sensitive).
 * 2. Pressing Enter inside the input does NOT submit — defends against the
 *    "held-down Enter after typing the last character" mis-click.
 * 3. Input is cleared on every open so a stale match never carries over.
 */
export function DeleteProjectDialog({
  open,
  onOpenChange,
  projectName,
  isPending = false,
  onConfirm,
}: DeleteProjectDialogProps) {
  const [value, setValue] = React.useState('')
  const inputRef = React.useRef<HTMLInputElement>(null)

  const matches = value === projectName
  const canSubmit = matches && !isPending

  // Reset input on every open and shift focus into it. The setTimeout
  // gives Radix Dialog a tick to mount the input before we focus it.
  React.useEffect(() => {
    if (open) {
      setValue('')
      const t = setTimeout(() => inputRef.current?.focus(), 30)
      return () => clearTimeout(t)
    }
  }, [open])

  const handleSubmit = () => {
    if (!canSubmit) return
    onConfirm(value)
  }

  const handleInputKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    // Block Enter — defence against the user keeping Enter held down
    // while they pasted the project name.
    if (e.key === 'Enter') {
      e.preventDefault()
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="max-w-md gap-0 p-0 overflow-hidden"
        onEscapeKeyDown={() => onOpenChange(false)}
      >
        {/* Same gradient top strip as ConfirmDialog — visual continuity. */}
        <div className="h-0.5 w-full bg-gradient-to-r from-destructive/80 via-destructive to-destructive/20" />

        <div className="p-6 pb-5">
          <DialogHeader className="space-y-3 text-left">
            <div className="flex items-center gap-3">
              <div className="flex h-10 w-10 items-center justify-center rounded-full bg-destructive/10 text-destructive ring-1 ring-destructive/30">
                <ShieldAlert className="h-5 w-5" strokeWidth={2.25} />
              </div>
              <span className="text-[10px] font-semibold uppercase tracking-[0.18em] text-destructive/80">
                Permanent action
              </span>
            </div>

            <DialogTitle className="text-xl leading-tight">
              Delete project
            </DialogTitle>

            <DialogDescription className="text-sm leading-relaxed">
              This permanently removes the project record, every analysis run,
              the graph, the vector embeddings, the cloned source tree and the
              project&apos;s roles. Its knowledge and conventions are archived
              first — an admin can download them from System Health. The rest
              has no undo.
            </DialogDescription>
          </DialogHeader>

          {/* Type-to-confirm region. The label sits inline with the
              monospace project name so the user can copy it directly. */}
          <div className="mt-5 space-y-2">
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 text-sm">
              <label
                htmlFor="confirm-name-input"
                className="text-foreground"
              >
                Type
              </label>
              <code className="rounded-sm border border-border/60 bg-muted/60 px-1.5 py-0.5 font-mono text-[12.5px] text-foreground break-all">
                {projectName}
              </code>
              <span className="text-muted-foreground">to confirm:</span>
            </div>

            <div
              className={cn(
                'group relative rounded-md border bg-background transition-colors',
                matches
                  ? 'border-destructive/60 ring-1 ring-destructive/30'
                  : 'border-border focus-within:border-destructive/50',
              )}
            >
              <input
                id="confirm-name-input"
                ref={inputRef}
                type="text"
                autoComplete="off"
                autoCorrect="off"
                autoCapitalize="off"
                spellCheck={false}
                value={value}
                onChange={(e) => setValue(e.target.value)}
                onKeyDown={handleInputKeyDown}
                disabled={isPending}
                aria-invalid={value.length > 0 && !matches}
                aria-describedby="confirm-name-hint"
                className={cn(
                  'w-full rounded-md bg-transparent px-3 py-2 pr-9 font-mono text-sm outline-none',
                  'placeholder:text-muted-foreground/50',
                  'disabled:cursor-not-allowed disabled:opacity-60',
                )}
                placeholder={projectName}
              />
              {matches && (
                <Check
                  className="pointer-events-none absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 text-destructive"
                  strokeWidth={2.5}
                  aria-hidden
                />
              )}
            </div>

            <p
              id="confirm-name-hint"
              className={cn(
                'text-[11px] tabular-nums tracking-wide transition-colors',
                matches
                  ? 'text-destructive/80'
                  : 'text-muted-foreground/70',
              )}
            >
              {matches
                ? 'Match — confirm to delete.'
                : 'Names must match exactly. Whitespace and capitalisation count.'}
            </p>
          </div>
        </div>

        <DialogFooter className="flex-row items-center justify-end gap-2 border-t bg-muted/30 px-6 py-3">
          <span className="mr-auto hidden sm:inline text-[10px] uppercase tracking-wider text-muted-foreground/60">
            Esc to cancel
          </span>
          <Button
            variant="ghost"
            size="sm"
            onClick={() => onOpenChange(false)}
            disabled={isPending}
          >
            Cancel
          </Button>
          <Button
            variant="destructive"
            size="sm"
            onClick={handleSubmit}
            disabled={!canSubmit}
          >
            {isPending ? 'Deleting…' : 'Delete project'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
