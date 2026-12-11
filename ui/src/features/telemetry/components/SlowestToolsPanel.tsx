import { useQuery } from '@tanstack/react-query'
import { Card } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Gauge } from 'lucide-react'
import { getSlowestTools } from '../api/telemetryApi'
import type { SlowestToolEntry } from '../types/telemetry'

const EMPTY: SlowestToolEntry[] = []

function formatMs(ms: number): string {
  if (ms < 1000) return `${ms}ms`
  return `${(ms / 1000).toFixed(2)}s`
}

function severityClass(p95Ms: number): string {
  if (p95Ms >= 5000) return 'text-red-500'
  if (p95Ms >= 2000) return 'text-orange-500'
  if (p95Ms >= 1000) return 'text-yellow-600 dark:text-yellow-500'
  return 'text-foreground'
}

export function SlowestToolsPanel() {
  const { data, isLoading } = useQuery({
    queryKey: ['slowest-tools', 5],
    queryFn: () => getSlowestTools({ limit: 5 }),
    refetchInterval: 30_000,
    // No `refetchIntervalInBackground`: this is a panel, and the pause a
    // hidden tab imposes is CORRECT here — nobody is waiting on an outcome.
    // What bounds the staleness on RETURN is this interval, not a focus
    // refetch: nothing here sets `refetchOnWindowFocus`, so it keeps the
    // library default of true — and that only fires on STALE data, which
    // `defaultQueryOptions`' five-minute `staleTime` prevents. Stated rather
    // than left to the default, because the default is also what a site that
    // DOES need the flag looks like.
  })

  const tools = data?.tools ?? EMPTY
  // Coverage for this list, and it qualifies an ABSENCE rather than a number
  // (AF-371). A tool that lost four calls falls under the five-call floor and
  // drops out of the answer entirely, so the reader sees "these are the slowest"
  // with the slow one missing. A vanished row cannot carry its own marker, which
  // is why the figure sits on the panel.
  const dropped = data?.dropped_events ?? 0

  // Silence is the normal state — but ONLY when nothing was lost. An empty list
  // under a known gap is the exact case the figure exists to describe, and staying
  // quiet there would report inability as "no slow tools".
  if (isLoading) return null
  if (tools.length === 0 && dropped === 0) return null

  return (
    <Card className="p-4">
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2">
          <Gauge className="h-4 w-4 text-muted-foreground" />
          <h4 className="text-sm font-medium">Slowest MCP tools</h4>
        </div>
        <div className="flex items-center gap-2">
          {dropped > 0 && (
            <Badge data-testid="slowest-dropped-badge" variant="destructive">
              {dropped} lost
            </Badge>
          )}
          <Badge variant="outline" className="text-[10px]">
            last {data?.window_hours ?? 24}h · p95 latency
          </Badge>
        </div>
      </div>
      {tools.length > 0 && (
        <div className="grid grid-cols-1 md:grid-cols-5 gap-2">
          {tools.map((t) => (
            <div
              key={t.tool_name}
              className="rounded-md border bg-muted/30 px-3 py-2 flex flex-col"
              title={`${t.call_count} call${t.call_count === 1 ? '' : 's'} in the last 24h`}
            >
              <span className="font-mono text-xs text-muted-foreground truncate">
                {t.tool_name}
              </span>
              <span className={`text-xl font-semibold tabular-nums ${severityClass(t.latency_p95_ms)}`}>
                {formatMs(t.latency_p95_ms)}
              </span>
              <span className="text-[10px] text-muted-foreground">
                {t.call_count} calls
              </span>
            </div>
          ))}
        </div>
      )}
      {dropped > 0 && (
        <p
          className="text-xs text-muted-foreground mt-2"
          data-testid="slowest-dropped-hint"
        >
          {dropped} event{dropped === 1 ? '' : 's'} never reached the database in this
          window. Tools are listed only from 5 calls up, so one that lost calls can be
          missing from this list entirely — read it as incomplete, not as the whole
          picture.
        </p>
      )}
    </Card>
  )
}

export default SlowestToolsPanel
