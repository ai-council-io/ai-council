import { AlertTriangle } from 'lucide-react'
import type { RateLimitStatus } from '../api/use-claude-ws'
import { formatReset, limitHeadline } from '../lib/rate-limit-banner'

interface Props {
  status: RateLimitStatus
  onDismiss: () => void
}

export function RateLimitBanner({ status, onDismiss }: Props) {
  const severity = status.status === 'exceeded' ? 'error' : 'warn'
  const colorClass =
    severity === 'error'
      ? 'bg-destructive/10 text-destructive'
      : 'bg-amber-500/10 text-amber-800 dark:text-amber-300'

  const headline = limitHeadline(status)

  // The REASON is a wire token meant for an administrator
  // ("org_level_disabled"), and it was being shown to whoever happened to be
  // chatting. What they can act on is whether overage will cover them.
  const overageNote = status.overageDisabledReason
    ? ' · overage is off'
    : status.isUsingOverage
      ? ' · using overage'
      : ''

  return (
    <div className={`flex items-start justify-between gap-2 border-b px-4 py-2 text-sm ${colorClass}`}>
      <div className="flex items-start gap-2">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
        <span>
          {headline} · resets {formatReset(status.resetsAt)}
          {overageNote}
        </span>
      </div>
      <button
        type="button"
        onClick={onDismiss}
        className="shrink-0 text-xs underline opacity-80 hover:opacity-100"
      >
        dismiss
      </button>
    </div>
  )
}
