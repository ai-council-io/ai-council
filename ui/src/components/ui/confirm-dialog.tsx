import * as React from 'react'
import { AlertTriangle } from 'lucide-react'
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

export interface ConfirmDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  title: string
  description?: React.ReactNode
  itemName?: string
  itemHint?: string
  confirmLabel?: string
  cancelLabel?: string
  onConfirm: () => void
  isPending?: boolean
  tone?: 'destructive' | 'default'
  reversibilityNote?: string
}

export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  itemName,
  itemHint,
  confirmLabel = 'Delete',
  cancelLabel = 'Cancel',
  onConfirm,
  isPending = false,
  tone = 'destructive',
  reversibilityNote,
}: ConfirmDialogProps) {
  const isDestructive = tone === 'destructive'

  const handleConfirm = () => {
    if (isPending) return
    onConfirm()
  }

  const opener = React.useRef<Element | null>(null)
  const initial = React.useRef<HTMLButtonElement>(null)

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="max-w-md gap-0 p-0 overflow-hidden"
        onOpenAutoFocus={event => focusConfirmation(event, opener, initial.current)}
        onCloseAutoFocus={event => restoreFocus(event, opener.current)}
      >
        <div
          className={cn(
            'h-0.5 w-full',
            isDestructive
              ? 'bg-gradient-to-r from-destructive/80 via-destructive to-destructive/20'
              : 'bg-gradient-to-r from-primary/80 via-primary to-primary/20',
          )}
        />

        <div className="p-6 pb-4">
          <DialogHeader className="space-y-3 text-left">
            <div className="flex items-center gap-3">
              <div
                className={cn(
                  'flex h-10 w-10 items-center justify-center rounded-full ring-1',
                  isDestructive
                    ? 'bg-destructive/10 text-destructive ring-destructive/30'
                    : 'bg-primary/10 text-primary ring-primary/30',
                )}
              >
                <AlertTriangle className="h-5 w-5" strokeWidth={2.25} />
              </div>
              <span
                className={cn(
                  'text-[10px] font-semibold uppercase tracking-[0.18em]',
                  isDestructive ? 'text-destructive/80' : 'text-primary/80',
                )}
              >
                {isDestructive ? 'Destructive action' : 'Confirm action'}
              </span>
            </div>

            <DialogTitle className="text-xl leading-tight">{title}</DialogTitle>

            {description && (
              <DialogDescription className="text-sm leading-relaxed">
                {description}
              </DialogDescription>
            )}
          </DialogHeader>

          {itemName && (
            <div
              className={cn(
                'mt-4 rounded-sm border-l-2 bg-muted/40 px-3 py-2',
                isDestructive ? 'border-l-destructive/60' : 'border-l-primary/60',
              )}
            >
              {itemHint && (
                <div className="text-[10px] font-medium uppercase tracking-wider text-muted-foreground/70">
                  {itemHint}
                </div>
              )}
              <div className="font-mono text-sm break-all text-foreground">
                {itemName}
              </div>
            </div>
          )}

          {reversibilityNote && (
            <p className="mt-3 text-xs italic text-muted-foreground">
              {reversibilityNote}
            </p>
          )}
        </div>

        <DialogFooter className="flex-row items-center justify-end gap-2 border-t bg-muted/30 px-6 py-3">
          <span className="mr-auto hidden sm:inline text-[10px] uppercase tracking-wider text-muted-foreground/60">
            Esc to cancel
          </span>
          <Button
            ref={isDestructive ? initial : undefined}
            variant="ghost"
            size="sm"
            onClick={() => onOpenChange(false)}
            disabled={isPending}
          >
            {cancelLabel}
          </Button>
          <Button
            variant={isDestructive ? 'destructive' : 'default'}
            size="sm"
            onClick={handleConfirm}
            disabled={isPending}
            ref={isDestructive ? undefined : initial}
          >
            {isPending ? 'Working…' : confirmLabel}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function focusConfirmation(event: Event, opener: React.RefObject<Element | null>, button: HTMLButtonElement | null) {
  opener.current = document.activeElement
  event.preventDefault()
  button?.focus()
}

function restoreFocus(event: Event, opener: Element | null) {
  if (opener instanceof HTMLElement && opener.isConnected) {
    event.preventDefault()
    opener.focus({ preventScroll: true })
  }
}
