import { AlertTriangle, Ban, CheckSquare, Lock, ShieldAlert, Square, Upload } from 'lucide-react'
import { useState } from 'react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { describePolicyReason } from '@/features/workspace/lib/policy-reasons'
import { cn } from '@/lib/utils'
import type { PushPolicyViolationDetail } from '@/types/api'


// PushPolicyModal — workspace push policy gate (T8.3.5.b.2, P8, ADR-024).
//
// Built from the app's Dialog parts. Two render paths driven by the
// api-gateway 412 detail.type (T8.3.5.a contract):
//
//   * `policy_blocked`         →  "Blocked by branch protection" (destructive,
//                                  every reason marked, nothing to tick)
//   * `confirmations_missing`  →  "Needs your confirmation" (amber, one
//                                  checkbox per reason; Push enables when all
//                                  are ticked)
//
// Each toggle carries `data-state` = unchecked | checked | blocked, and the
// data-testid markers (push-policy-modal{,-transmit}, push-policy-reason-{code})
// are what tests and the e2e runbook address.


export interface PushPolicyModalProps {
  /** When non-null, the modal is open driven by the 412 detail. */
  detail: PushPolicyViolationDetail | null
  /** True while the retry-with-confirmations push is in flight. */
  isPending: boolean
  /** Cancel/dismiss — clears the detail and closes the modal. */
  onClose: () => void
  /**
   * Re-fires the push with `confirmed_reasons` populated.  Only
   * invoked on the `confirmations_missing` path; the BLOCK path's
   * Push button is disabled (no submit possible).
   */
  onRetry: (confirmedReasons: string[]) => void
}


export function PushPolicyModal({
  detail, isPending, onClose, onRetry,
}: PushPolicyModalProps) {
  // Operator-ticked reasons.  Reset whenever a fresh detail lands so
  // a previous attempt's checks don't leak into a re-opened modal. We track
  // the detail identity via a render-time sentinel rather than useEffect,
  // since `detail` from the API is a new object on each violation.
  const [ticked, setTicked] = useState<Set<string>>(new Set())
  const [tickedFor, setTickedFor] = useState(detail)
  if (tickedFor !== detail) {
    setTickedFor(detail)
    setTicked(new Set())
  }

  if (!detail) return null

  const isBlocked = detail.type === 'policy_blocked'
  const allTicked =
    !isBlocked && detail.reasons.every((r) => ticked.has(r))
  const tickedCount = ticked.size
  const totalReasons = detail.reasons.length

  const toggle = (code: string) => {
    setTicked((prev) => {
      const next = new Set(prev)
      if (next.has(code)) next.delete(code)
      else next.add(code)
      return next
    })
  }

  const handleSubmit = () => {
    if (isBlocked || !allTicked || isPending) return
    onRetry(Array.from(ticked))
  }

  const summary = isBlocked
    ? 'Push refused by branch protection. Cannot be overridden.'
    : `${totalReasons} confirmation${totalReasons === 1 ? '' : 's'} required before push.`

  return (
    <Dialog
      open={detail !== null}
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
    >
      <DialogContent
        data-testid="push-policy-modal"
        className="max-h-[90dvh] overflow-y-auto sm:max-w-xl"
      >
        <DialogHeader>
          <DialogTitle
            className={cn(
              'flex items-center gap-2',
              isBlocked ? 'text-destructive' : 'text-amber-800 dark:text-amber-300',
            )}
          >
            {isBlocked
              ? <ShieldAlert className="h-4 w-4 shrink-0" />
              : <AlertTriangle className="h-4 w-4 shrink-0" />}
            {isBlocked ? 'Push blocked' : 'Confirm before pushing'}
          </DialogTitle>
          <DialogDescription>
            The branch you push to has rules on the forge. They are listed below.
          </DialogDescription>
        </DialogHeader>

        <div
          data-testid="push-policy-modal-status-banner"
          className={cn(
            'flex items-start gap-2 rounded-md border px-3 py-2 text-sm',
            isBlocked
              ? 'border-destructive/40 bg-destructive/5'
              : 'border-amber-500/40 bg-amber-500/10',
          )}
        >
          <p className="min-w-0">
            <span
              data-testid="push-policy-modal-status-label"
              className={cn(
                'font-medium',
                isBlocked ? 'text-destructive' : 'text-amber-800 dark:text-amber-300',
              )}
            >
              {isBlocked ? 'Blocked by branch protection. ' : 'Needs your confirmation. '}
            </span>
            <span className="text-foreground/80">{summary}</span>
          </p>
        </div>

        <ol className="list-none space-y-2">
          {detail.reasons.map((code) => {
            const info = describePolicyReason(code)
            const isTicked = ticked.has(code)
            const state = isBlocked ? 'blocked' : isTicked ? 'checked' : 'unchecked'
            const Mark = isBlocked ? Ban : isTicked ? CheckSquare : Square

            return (
              <li
                key={code}
                data-testid={`push-policy-reason-${code}`}
                data-code={code}
                className={cn(
                  'flex items-start gap-3 rounded-md border border-l-2 px-3 py-2',
                  isBlocked
                    ? 'border-l-destructive/60'
                    : isTicked
                      ? 'border-l-emerald-500/60'
                      : 'border-l-amber-500/60',
                )}
              >
                <button
                  type="button"
                  data-testid={`push-policy-reason-toggle-${code}`}
                  data-state={state}
                  disabled={isBlocked || isPending}
                  onClick={() => toggle(code)}
                  aria-label={
                    isBlocked
                      ? `${info.label} (cannot be overridden)`
                      : `Toggle confirmation: ${info.label}`
                  }
                  aria-pressed={isBlocked ? undefined : isTicked}
                  className={cn(
                    'mt-0.5 shrink-0 rounded-sm transition-colors',
                    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                    isBlocked
                      ? 'cursor-not-allowed text-destructive'
                      : isTicked
                        ? 'text-emerald-700 dark:text-emerald-400'
                        : 'text-amber-700 hover:text-amber-800 dark:text-amber-400 dark:hover:text-amber-300',
                    'disabled:opacity-70',
                  )}
                >
                  <Mark className="h-4 w-4" aria-hidden="true" />
                </button>
                <div className="min-w-0 flex-1 space-y-0.5">
                  <div className="text-sm font-medium">{info.label}</div>
                  <div className="text-xs text-muted-foreground">{info.explanation}</div>
                </div>
              </li>
            )
          })}
        </ol>

        <p
          data-testid="push-policy-modal-message"
          className="text-xs text-muted-foreground wrap-anywhere"
        >
          {detail.message}
        </p>

        <DialogFooter className="items-center sm:justify-between">
          <span
            data-testid="push-policy-modal-progress"
            className="text-xs text-muted-foreground"
          >
            {isBlocked
              ? 'Branch protection forbids this push.'
              : (
                  <>
                    <span className="tabular-nums">{tickedCount}</span>
                    {' of '}
                    <span className="tabular-nums">{totalReasons}</span>
                    {' acknowledged'}
                  </>
                )}
          </span>
          <div className="flex flex-wrap items-center justify-end gap-2">
            <Button
              type="button"
              variant="outline"
              data-testid="push-policy-modal-cancel"
              onClick={onClose}
            >
              Cancel
            </Button>
            <Button
              type="button"
              data-testid="push-policy-modal-transmit"
              disabled={isBlocked || !allTicked || isPending}
              onClick={handleSubmit}
              title={
                isBlocked
                  ? 'Branch protection forbids this push'
                  : !allTicked
                    ? 'Acknowledge every reason to push'
                    : isPending
                      ? 'Push in flight'
                      : 'Push to the remote'
              }
            >
              {isBlocked ? <Lock /> : <Upload />}
              {isPending ? 'Pushing…' : isBlocked ? 'Blocked' : 'Push'}
            </Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export default PushPolicyModal
