import { useQuery } from '@tanstack/react-query'
import { Card } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { EmptyState } from '@/components/common/EmptyState'
import { BarChart3, Clock } from 'lucide-react'
import { getActiveSessions } from '../api/telemetryApi'
import type { ActiveSessionSummary } from '../types/telemetry'
import { useMemo } from 'react'

const EMPTY_SESSIONS: ActiveSessionSummary[] = []

/**
 * Computes tool call statistics from active sessions.
 * In a real scenario, this would come from a dedicated analytics API.
 * For now, it shows aggregated session stats.
 */
export function TopToolsPanel() {
  const { data, isLoading } = useQuery({
    queryKey: ['active-sessions-stats'],
    queryFn: () => getActiveSessions(),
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

  const sessions = useMemo(() => data?.sessions ?? EMPTY_SESSIONS, [data])

  const stats = useMemo(() => {
    if (sessions.length === 0) return null
    const totalCalls = sessions.reduce((sum, s) => sum + s.tool_calls_so_far, 0)
    const totalFiles = sessions.reduce((sum, s) => sum + s.edited_files_count, 0)
    const avgCalls = sessions.length > 0 ? Math.round(totalCalls / sessions.length) : 0
    const clients = new Map<string, number>()
    for (const s of sessions) {
      const c = s.client_name || 'unknown'
      clients.set(c, (clients.get(c) || 0) + 1)
    }
    return { totalCalls, totalFiles, avgCalls, clients }
  }, [sessions])

  if (isLoading) return <LoadingSpinner />

  if (!stats) {
    return (
      <EmptyState
        icon={<BarChart3 className="h-8 w-8" />}
        title="No session data"
        description="Tool statistics will appear when sessions are active."
      />
    )
  }

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
        <Card className="p-4">
          <div className="text-xs text-muted-foreground mb-1">Active Sessions</div>
          <div className="text-2xl font-bold tabular-nums">{sessions.length}</div>
        </Card>
        <Card className="p-4">
          <div className="text-xs text-muted-foreground mb-1">Total Tool Calls</div>
          <div className="text-2xl font-bold tabular-nums">{stats.totalCalls}</div>
        </Card>
        <Card className="p-4">
          <div className="text-xs text-muted-foreground mb-1">Avg Calls / Session</div>
          <div className="text-2xl font-bold tabular-nums">{stats.avgCalls}</div>
        </Card>
        <Card className="p-4">
          <div className="text-xs text-muted-foreground mb-1">Files Edited</div>
          <div className="text-2xl font-bold tabular-nums">{stats.totalFiles}</div>
        </Card>
      </div>

      {stats.clients.size > 0 && (
        <Card className="p-4">
          <div className="flex items-center gap-2 mb-3">
            <Clock className="h-4 w-4 text-muted-foreground" />
            <h4 className="text-sm font-medium">Sessions by Client</h4>
          </div>
          <div className="space-y-2">
            {Array.from(stats.clients.entries())
              .sort((a, b) => b[1] - a[1])
              .map(([client, count]) => (
                <div key={client} className="flex items-center justify-between">
                  <Badge variant="secondary">{client}</Badge>
                  <span className="text-sm tabular-nums">{count} sessions</span>
                </div>
              ))}
          </div>
        </Card>
      )}
    </div>
  )
}
