import { Button } from '@/components/ui/button'
import { unattributedCause, type RunGroup, type UnattributedCallCount } from '../lib/run-kinds'

/**
 * The notes Tool adoption prints under its badges, each one a small piece of its own: the panel
 * was already past the size limits, and every note added inline made it longer.
 */

/** A run filter that leaves the window empty says so, and offers the way back. */
export function RunFilterEmpty(props: {
  group: RunGroup
  totalCalls: number
  windowDays: number
  onShowAll?: () => void
}) {
  const { group, totalCalls, windowDays, onShowAll } = props
  if (group.kinds.length === 0 || totalCalls > 0) return null
  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="run-filter-empty">
      <p className="text-xs text-muted-foreground">
        No calls by {group.label.toLowerCase()} in the last {windowDays} days.
      </p>
      {onShowAll && (
        <Button variant="outline" size="sm" className="h-7 text-xs" onClick={onShowAll}>
          Show all calls
        </Button>
      )}
    </div>
  )
}

/** Calls that name no session, and — per (session source, kind of run) — what repairs them. */
export function UnattributedHint(props: {
  unattributed: number
  totalCalls: number
  causes: readonly UnattributedCallCount[]
}) {
  const { unattributed, totalCalls, causes } = props
  if (unattributed === 0) return null
  return (
    <div className="space-y-1" data-testid="unattributed-calls-hint">
      <p className="text-xs text-muted-foreground">
        {unattributed} of {totalCalls} calls name no session, so they belong to no row in
        Sessions.{causes.length > 0 ? ' Why, and what repairs it:' : ''}
      </p>
      <CountedLines testId="unattributed-causes" rowTestId="unattributed-cause" rows={
        causes.map((c) => ({ key: `${c.session_source}/${c.run_kind}`, count: c.calls, text: unattributedCause(c) }))
      } />
    </div>
  )
}

/** Hook events that carried no clock of their own, named by the sessions that sent them. */
export function ReceiptClockHint(props: {
  receipt: number
  asked: number
  senders: readonly { session_id: string; events: number }[]
  senderCount: number
}) {
  const { receipt, asked, senders, senderCount } = props
  if (receipt === 0) return null
  const one = receipt === 1
  return (
    <div className="space-y-1" data-testid="receipt-clock-hint">
      <p className="text-xs text-muted-foreground">
        {receipt} of {asked} hook event{asked === 1 ? '' : 's'} arrived with no clock of{' '}
        {one ? 'its' : 'their'} own, so {one ? 'its' : 'their'} event time is our receipt time.
        {senderCount > 0 && ` Sent by ${senderCount} session${senderCount === 1 ? '' : 's'}:`}
      </p>
      <CountedLines testId="receipt-clock-sessions" mono more={senderCount - senders.length} rows={
        senders.map((s) => ({ key: s.session_id, count: s.events, text: s.session_id }))
      } />
      <p className="text-xs text-muted-foreground">
        A hook installed before the clock change sends none — reinstall it with{' '}
        <code className="font-mono">scripts/install-hooks.sh</code>. So does anything that posts
        to <code className="font-mono">/telemetry/hook-events</code> without{' '}
        <code className="font-mono">occurred_at_ms</code>; the session ids say which.
      </p>
    </div>
  )
}

/** A short list of "count — text" lines, with how many more there are when the list is cut. */
function CountedLines(props: {
  testId: string
  rowTestId?: string
  rows: readonly { key: string; count: number; text: string }[]
  mono?: boolean
  more?: number
}) {
  const { testId, rowTestId, rows, mono = false, more = 0 } = props
  if (rows.length === 0) return null
  return (
    <ul className="space-y-1 text-xs text-muted-foreground" data-testid={testId}>
      {rows.map((row) => (
        <li key={row.key} className="flex gap-2" data-testid={rowTestId}>
          <span className="w-14 shrink-0 text-right font-medium tabular-nums text-foreground">
            {row.count.toLocaleString()}
          </span>
          <span className={mono ? 'min-w-0 truncate font-mono' : 'min-w-0'} title={row.text}>
            {row.text}
          </span>
        </li>
      ))}
      {more > 0 && <li>and {more} more</li>}
    </ul>
  )
}
