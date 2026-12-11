import { useQuery } from '@tanstack/react-query'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { ListChecks } from 'lucide-react'
import { apiClient } from '@/lib/api-client'

interface CheckpointOutcomes {
  delivered: number
  missed: number
  window_days: number
  /** Whether this reader was allowed to be asked at all. A caller with no tenant lens gets
   *  zeros and `false` — "nobody was asked" must not read as "nothing failed". */
  measured: boolean
}

/**
 * Whether the completion checklist is reaching agents at the end of their turns.
 *
 * Until 2026-10-16 the answer existed only in `/tmp/ai-council-hooks.log` on whichever machine
 * the turn ended on: a timeout wrote one line there and the hook exited 0. Measured over two
 * generations of that file on 2026-10-15 — 3 checklists delivered, 9 skipped on timeout — which
 * is the kind of fact an administrator is supposed to be able to read here rather than by
 * grepping a developer's laptop (the convention "Admin observability lives in the Council UI").
 *
 * Both counts are shown, because the rate needs a denominator and the denominator is their sum.
 * With nothing in the window there is no rate: the figure is an em dash with a title saying so,
 * never 0% — a zero here would read as "checked, all arriving".
 *
 * What this panel cannot see: a turn whose hook could not post the event at all (no token, no
 * project, the gateway down). Those are in neither count, so a stand where the POST itself fails
 * looks like a quiet period.
 */
export function CheckpointDeliveryPanel() {
  const { data, isLoading } = useQuery({
    queryKey: ['completion-checkpoint'],
    // No `refetchIntervalInBackground`: nobody is waiting on this outcome, so the pause a hidden
    // tab imposes is CORRECT here — the flag would poll for a reader who is not looking. What
    // bounds the staleness on return is this interval, not a focus refetch: the client's default
    // `staleTime` is five minutes, so coming back inside it makes no request at all.
    refetchInterval: 60_000,
    queryFn: async (): Promise<CheckpointOutcomes> => {
      const resp = await apiClient.get('/telemetry/completion-checkpoint')
      return resp.data
    },
  })

  const delivered = data?.delivered ?? 0
  const missed = data?.missed ?? 0
  const total = delivered + missed
  const missRate = total > 0 ? Math.round((missed / total) * 100) : null
  const windowDays = data?.window_days ?? 30

  return (
    <Card data-testid="checkpoint-delivery-panel">
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-2 text-sm font-medium">
          <ListChecks className="h-4 w-4" />
          Completion checklist ({windowDays}d)
          {missRate !== null && (
            <Badge variant={missRate > 0 ? 'destructive' : 'secondary'}>
              {missRate}% missed ({missed}/{total})
            </Badge>
          )}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {isLoading && <p className="text-xs text-muted-foreground">Loading…</p>}
        {!isLoading && (
          <>
            <div className="flex gap-6">
              <div>
                <p className="text-2xl font-semibold tabular-nums" data-testid="checkpoint-delivered">
                  {delivered.toLocaleString()}
                </p>
                <p className="text-xs text-muted-foreground">reached the agent</p>
              </div>
              <div>
                <p className="text-2xl font-semibold tabular-nums" data-testid="checkpoint-missed">
                  {missed.toLocaleString()}
                </p>
                <p className="text-xs text-muted-foreground">the server did not answer in time</p>
              </div>
              <div>
                <p
                  className="text-2xl font-semibold tabular-nums"
                  data-testid="checkpoint-miss-rate"
                  title={
                    missRate === null
                      ? 'No completion checklist was fetched in this window, so there is no rate to compute.'
                      : undefined
                  }
                >
                  {missRate === null ? '—' : `${missRate}%`}
                </p>
                <p className="text-xs text-muted-foreground">missed</p>
              </div>
            </div>
            <p className="text-xs text-muted-foreground">
              {data?.measured === false
                ? 'Switch to a company to read its checkpoints — this view was not asked about any.'
                : 'The checklist is fetched by the Stop hook when a turn ends with uncommitted changes. A miss is fail-open: nothing was blocked, and the agent was told it did not arrive.'}
            </p>
          </>
        )}
      </CardContent>
    </Card>
  )
}
