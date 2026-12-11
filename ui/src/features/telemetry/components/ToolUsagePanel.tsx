import { useState } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { ShowMoreRows } from '@/components/common/ShowMoreRows'
import { REVEAL_STEP } from '@/lib/use-incremental-reveal'
import { PackageX } from 'lucide-react'
import { useToolUsage } from '../api/use-tool-usage'
import { ALL_RUNS, type RunGroup } from '../lib/run-kinds'
import { ReceiptClockHint, RunFilterEmpty, UnattributedHint } from './ToolUsageHints'

// How many called tools the list opens with; the rest are one click away, never only counted.
const FIRST_TOOLS = 15

interface ToolUsagePanelProps {
  /** Whose calls to count; every call by default. */
  runGroup?: RunGroup
  /** Leave the filter, from the empty state a narrowed window can produce. */
  onShowAll?: () => void
}

/**
 * Adoption diagnostics (A4): every registered MCP tool with its call count
 * over the window. Never-called tools are the review signal — a trigger to
 * fix descriptions / move the function into a hook — NEVER a removal
 * criterion by itself.
 *
 * Under a run filter a zero means "not called by these runs", which is not a review signal at
 * all — a background job is not supposed to call most tools — so the wording changes with it.
 */
export function ToolUsagePanel({ runGroup = ALL_RUNS, onShowAll }: ToolUsagePanelProps = {}) {
  const { data, isLoading } = useToolUsage(runGroup.kinds)
  const filtered = runGroup.kinds.length > 0
  const [toolLimit, setToolLimit] = useState(FIRST_TOOLS)

  const tools = data?.tools ?? []
  const unused = tools.filter((t) => t.call_count === 0)
  // How much of this window belongs to nobody. Attribution rests on whoever
  // spawns the client naming the run — MCP protocol 2026-07-28 made requests
  // self-contained, so the transport carries no session. When a spawner stops
  // setting the header the numbers keep coming and stop meaning anything: on
  // 2026-08-18 every call was unattributed and the only thing that said so was
  // a page full of sessions nobody had. Shown always, including at zero, so
  // "none unattributed" and "never measured" cannot look the same.
  const unattributed = data?.unattributed_calls ?? 0
  const totalCalls = data?.total_calls ?? 0
  // Why they are unnamed, as the server split them (migration 024) — the pair of who named the
  // session and what kind of run it was, because the repair depends on both.
  const causes = data?.unattributed_by_cause ?? []
  const unattributedPct =
    totalCalls > 0 ? Math.round((unattributed / totalCalls) * 100) : 0
  // And how many calls never reached the database at all. The producer used to
  // drop a whole batch on the first flush error and count it in its own Prometheus
  // registry, which no page can read — so a window that lost half its calls looked
  // like a quiet window. Rendered only when non-zero: unlike attribution, "no gaps"
  // is the normal state and a permanent zero would train the eye to skip it.
  const dropped = data?.dropped_events ?? 0
  // And which clock stamped the hook events behind these numbers (AF-194). A hook
  // that stops sending its own time does not fail: its events keep arriving stamped
  // with our receipt, and every duration derived from them silently becomes a
  // measurement of our own scheduling. `receipt` is the signal and its normal value
  // is zero; `unstamped` is coverage, not a quieter kind of `receipt`, so the two
  // are never added together.
  const clientClock = data?.hook_events_client_clock ?? 0
  const receiptClock = data?.hook_events_receipt_clock ?? 0
  const unstampedClock = data?.hook_events_unstamped_clock ?? 0
  // Denominator is what was ASKED, not what exists: on the live stand 9 617 of
  // 14 849 hook events predate the columns, so dividing by the total would have
  // reported a healthy install as 65% stale.
  const askedClock = clientClock + receiptClock
  const used = tools
    .filter((t) => t.call_count > 0)
    .sort((a, b) => b.call_count - a.call_count)

  return (
    <Card data-testid="tool-usage-panel">
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-2 text-sm font-medium">
          <PackageX className="h-4 w-4" />
          Tool adoption ({data?.window_days ?? 30}d)
          <Badge variant={unused.length > 0 && !filtered ? 'destructive' : 'secondary'}>
            {unused.length} {filtered ? 'not called' : 'unused'}
          </Badge>
          <Badge
            data-testid="unattributed-calls-badge"
            variant={unattributed > 0 ? 'destructive' : 'secondary'}
          >
            {unattributed} unattributed
            {totalCalls > 0 ? ` (${unattributedPct}%)` : ''}
          </Badge>
          {dropped > 0 && (
            <Badge data-testid="dropped-events-badge" variant="destructive">
              {dropped} lost
            </Badge>
          )}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {isLoading && <p className="text-xs text-muted-foreground">Loading…</p>}
        {!isLoading && (
          <RunFilterEmpty
            group={runGroup}
            totalCalls={totalCalls}
            windowDays={data?.window_days ?? 30}
            onShowAll={onShowAll}
          />
        )}
        <UnattributedHint unattributed={unattributed} totalCalls={totalCalls} causes={causes} />
        {dropped > 0 && (
          <p className="text-xs text-muted-foreground" data-testid="dropped-events-hint">
            {dropped} call{dropped === 1 ? '' : 's'} in this window never reached
            telemetry — the producer had to throw them away (service unreachable, or
            its queue outrun). Every count on this page is short by at least that much.
          </p>
        )}
        <ReceiptClockHint
          receipt={receiptClock}
          asked={askedClock}
          senders={data?.receipt_clock_sessions ?? []}
          senderCount={data?.receipt_clock_session_count ?? 0}
        />
        {unstampedClock > 0 && (
          <p className="text-xs text-muted-foreground" data-testid="unstamped-clock-hint">
            {unstampedClock} hook event{unstampedClock === 1 ? '' : 's'} in this window
            {unstampedClock === 1 ? ' predates' : ' predate'} the clock columns, so
            nobody ever asked which clock stamped{' '}
            {unstampedClock === 1 ? 'it' : 'them'}.
            {askedClock > 0
              ? ` The line above covers the ${askedClock.toLocaleString()} that were asked.`
              : ' Nothing in this window was asked, so there is no share to report.'}
          </p>
        )}
        {unused.length > 0 && (
          <div>
            <p className="mb-1 text-xs font-medium uppercase text-muted-foreground">
              {filtered
                ? `Not called by ${runGroup.label.toLowerCase()} in this window`
                : 'Zero calls — review candidates (fix description / hook), not removal'}
            </p>
            <div className="flex flex-wrap gap-1">
              {unused.map((t) => (
                <Badge key={t.tool_name} variant="outline" className="font-mono text-[10px]">
                  {t.tool_name}
                </Badge>
              ))}
            </div>
          </div>
        )}
        {used.length > 0 && (
          <div className="space-y-0.5">
            <p className="mb-1 text-xs font-medium uppercase text-muted-foreground">
              Called
            </p>
            {used.slice(0, toolLimit).map((t) => (
              <div key={t.tool_name} className="flex justify-between text-xs">
                <span className="truncate font-mono">{t.tool_name}</span>
                <span className="tabular-nums text-muted-foreground">{t.call_count}</span>
              </div>
            ))}
            <ShowMoreRows
              shown={Math.min(toolLimit, used.length)}
              total={used.length}
              hidden={used.length - toolLimit}
              onShowMore={() => setToolLimit((limit) => limit + REVEAL_STEP)}
            />
          </div>
        )}
      </CardContent>
    </Card>
  )
}
