import { ShieldAlert } from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import type { SmellDeltaViolationDetail } from '@/types/api'


// SmellDeltaModal — pre-MR critical-smell gate (T-WD-011, ADR-034).
//
// Built from the app's Dialog parts, like PushPolicyModal beside it.
//
//   1. Smell severity vocabulary (`critical`/`high`/...).  Default
//      backend threshold is `critical`, so every row here is
//      critical-or-above; the severity badge is destructive.
//   2. No admin override.  Smells are structural defects, not
//      user-defined rules — "override" has no defensible semantics.
//      The footer says so.
//   3. Per-violation rows show `smell_type`; sub-lines show
//      `file_path` + `entity_fqn` when present.


export interface SmellDeltaModalProps {
  /** When non-null, the modal is open driven by the 412 detail. */
  detail: SmellDeltaViolationDetail | null
  /** Cancel/dismiss — clears the detail and closes the modal. */
  onClose: () => void
}


export function SmellDeltaModal({ detail, onClose }: SmellDeltaModalProps) {
  if (!detail) return null

  const totalViolations = detail.violations.length
  const summary = totalViolations === 1
    ? '1 critical-severity smell refuses this push.'
    : `${totalViolations} critical-severity smells refuse this push.`

  return (
    <Dialog
      open={detail !== null}
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
    >
      <DialogContent
        data-testid="smell-delta-modal"
        className="max-h-[90dvh] overflow-y-auto sm:max-w-xl"
      >
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-destructive">
            <ShieldAlert className="h-4 w-4 shrink-0" />
            Push blocked by critical smells
          </DialogTitle>
          <DialogDescription>{summary}</DialogDescription>
        </DialogHeader>

        <div
          data-testid="smell-delta-modal-status-banner"
          className="flex items-start gap-2 rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm"
        >
          <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
          <p className="min-w-0">
            <span data-testid="smell-delta-modal-status-label" className="font-medium text-destructive">
              Push blocked.{' '}
            </span>
            <span className="text-foreground/80">{summary}</span>
          </p>
        </div>

        <ol className="list-none space-y-2">
          {detail.violations.map((violation, idx) => {
            const rowKey =
              `${violation.smell_type}:${violation.entity_fqn}:${violation.file_path}:${idx}`
            return (
              <li
                key={rowKey}
                data-testid={`smell-delta-violation-${violation.smell_type}`}
                data-smell-type={violation.smell_type}
                className="min-w-0 rounded-md border border-l-2 border-l-destructive/60 px-3 py-2"
              >
                <div className="flex flex-wrap items-baseline gap-2">
                  <span className="font-mono text-sm">{violation.smell_type}</span>
                  <span className="rounded-md bg-destructive/10 px-1.5 py-0.5 text-[11px] font-medium capitalize text-destructive">
                    {violation.severity}
                  </span>
                </div>
                <p className="mt-1 text-sm text-muted-foreground">{violation.description}</p>
                {(violation.file_path || violation.entity_fqn) && (
                  <ul
                    data-testid={`smell-delta-violation-${violation.smell_type}-meta`}
                    className="mt-1 list-none space-y-0.5"
                  >
                    {violation.file_path && (
                      <li className="font-mono text-xs text-muted-foreground break-all">
                        {violation.file_path}
                      </li>
                    )}
                    {violation.entity_fqn && (
                      <li className="font-mono text-xs text-muted-foreground/80 break-all">
                        {violation.entity_fqn}
                      </li>
                    )}
                  </ul>
                )}
              </li>
            )
          })}
        </ol>

        <p
          data-testid="smell-delta-modal-message"
          className="text-xs text-muted-foreground wrap-anywhere"
        >
          {detail.message}
        </p>

        {/* Smells have NO override path — a structural defect is fixed in the
            code, and the footer says so. */}
        <DialogFooter className="items-center sm:justify-between">
          <span
            data-testid="smell-delta-modal-progress"
            className="text-xs text-muted-foreground"
          >
            <span className="tabular-nums">{totalViolations}</span>
            {' critical smell'}
            {totalViolations === 1 ? '' : 's'}
            {' — fix in code, no override available'}
          </span>
          <Button
            type="button"
            variant="outline"
            data-testid="smell-delta-modal-cancel"
            onClick={onClose}
          >
            Close
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export default SmellDeltaModal
