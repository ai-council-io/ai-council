import { useQuery } from '@tanstack/react-query'
import { Card } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { Settings, Layers, Wrench, ToggleLeft, Users } from 'lucide-react'
import { extractApiError } from '@/lib/api-errors'
import { formatAbsoluteDate, formatRelativeTime } from '@/lib/format-date'
import { getMcpConfig } from '../api/telemetryApi'
import type { McpSessionToolView } from '../types/telemetry'
import { useState } from 'react'

const EMPTY_SESSIONS: McpSessionToolView[] = []

/**
 * MCP Live → Configuration.
 *
 * Modes belong to MCP sessions, not to the server (ADR-192): one session's `switch_mode`
 * never changes another session's tools. So the top row describes what a NEW session gets,
 * and the card below lists the open sessions that chose another tool set — the two questions
 * an administrator asked on 2026-09-30, when one agent's mode had hidden the write tools of
 * every user and nothing on screen could say which session did it.
 */
export function McpConfigPanel() {
  const [showTools, setShowTools] = useState(false)

  const { data: config, isLoading, error } = useQuery({
    queryKey: ['mcp-config'],
    queryFn: getMcpConfig,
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

  if (isLoading) return <LoadingSpinner />
  if (error) {
    return (
      <Card className="p-4">
        <p className="text-sm text-muted-foreground">
          The MCP server's configuration could not be read: {extractApiError(error, 'no answer')}
        </p>
      </Card>
    )
  }
  if (!config) return null

  const sessions = config.sessions_with_own_view ?? EMPTY_SESSIONS

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <Card className="p-4">
          <div className="flex items-center gap-2 mb-3">
            <Settings className="h-4 w-4 text-muted-foreground" />
            <h4 className="text-sm font-medium">Server profile</h4>
          </div>
          <Badge variant="default" className="text-sm">
            {config.profile}
          </Badge>
          {config.available_profiles && (
            <div className="mt-2 text-xs text-muted-foreground">
              Available: {config.available_profiles.join(', ')}
            </div>
          )}
        </Card>

        <Card className="p-4">
          <div className="flex items-center gap-2 mb-3">
            <Layers className="h-4 w-4 text-muted-foreground" />
            <h4 className="text-sm font-medium">Default context</h4>
          </div>
          <Badge variant="secondary" className="text-sm">
            {config.context}
          </Badge>
          <p className="mt-2 text-xs text-muted-foreground">
            A new session starts here. Modes are chosen per session with switch_mode and never
            change another session's tools.
          </p>
        </Card>

        <Card className="p-4">
          <div className="flex items-center gap-2 mb-3">
            <Wrench className="h-4 w-4 text-muted-foreground" />
            <h4 className="text-sm font-medium">Tools</h4>
          </div>
          <div className="text-2xl font-bold tabular-nums">
            {config.total_registered}
            <span className="text-sm font-normal text-muted-foreground"> registered</span>
          </div>
          <button
            type="button"
            onClick={() => setShowTools(!showTools)}
            aria-expanded={showTools}
            className="mt-2 text-xs text-primary hover:underline cursor-pointer"
          >
            {showTools ? 'Hide tool list' : 'Show tool list'}
          </button>
        </Card>
      </div>

      {showTools && config.active_tools && (
        <Card className="p-4">
          <div className="flex items-center gap-2 mb-3">
            <ToggleLeft className="h-4 w-4 text-muted-foreground" />
            <h4 className="text-sm font-medium">
              What a new session sees ({config.active_tools.length})
            </h4>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {config.active_tools.map((tool) => (
              <Badge key={tool} variant="outline" className="text-xs font-mono">
                {tool}
              </Badge>
            ))}
          </div>
        </Card>
      )}

      <SessionsWithTheirOwnTools sessions={sessions} total={config.total_registered} />
    </div>
  )
}

function SessionsWithTheirOwnTools({
  sessions,
  total,
}: {
  sessions: McpSessionToolView[]
  total: number
}) {
  return (
    <Card className="p-4" data-testid="sessions-with-own-tools">
      <div className="flex items-center justify-between gap-2 mb-3">
        <div className="flex items-center gap-2 min-w-0">
          <Users className="h-4 w-4 shrink-0 text-muted-foreground" />
          <h4 className="text-sm font-medium">Sessions with their own tool set</h4>
        </div>
        <Badge variant="outline" className="shrink-0 tabular-nums">
          {sessions.length}
        </Badge>
      </div>
      {sessions.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          Every session sees the full set. No open session has switched modes.
        </p>
      ) : (
        <ul className="divide-y">
          {sessions.map((view) => (
            <SessionRow key={`${view.session}-${view.since ?? ''}`} view={view} total={total} />
          ))}
        </ul>
      )}
    </Card>
  )
}

function SessionRow({ view, total }: { view: McpSessionToolView; total: number }) {
  const [showHidden, setShowHidden] = useState(false)
  const hidden = view.hidden_tools.length
  // The bar is the ratio the row is about: how much of the server's set this session kept.
  const share = total > 0 ? Math.round((view.visible_tool_count / total) * 100) : 0

  return (
    <li className="min-w-0 py-3 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span
          className="font-mono text-sm"
          title="Session id as MCP Live shows it in the Sessions tab"
        >
          {view.session || 'unnamed'}
        </span>
        <div className="flex flex-wrap gap-1">
          {view.modes.length > 0 ? (
            view.modes.map((mode) => (
              <Badge key={mode} variant="secondary" className="text-xs">
                {mode}
              </Badge>
            ))
          ) : (
            <span className="text-xs text-muted-foreground">no modes</span>
          )}
        </div>
        <span className="text-xs text-muted-foreground">
          context {view.context}, profile {view.profile}
        </span>
        {view.since && (
          <span
            className="ml-auto text-xs text-muted-foreground"
            title={formatAbsoluteDate(view.since)}
          >
            switched {formatRelativeTime(view.since)}
          </span>
        )}
      </div>

      <div className="mt-2 flex items-center gap-3">
        <div
          className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-muted"
          role="img"
          aria-label={`${view.visible_tool_count} of ${total} tools visible`}
        >
          <div className="h-full rounded-full bg-primary" style={{ width: `${share}%` }} />
        </div>
        <span className="shrink-0 text-xs tabular-nums">
          {view.visible_tool_count} of {total} tools
        </span>
      </div>

      {hidden > 0 && (
        <div className="mt-1">
          <button
            type="button"
            onClick={() => setShowHidden(!showHidden)}
            aria-expanded={showHidden}
            className="text-xs text-primary hover:underline cursor-pointer"
          >
            {showHidden ? 'Hide' : 'Show'} the {hidden} hidden {hidden === 1 ? 'tool' : 'tools'}
          </button>
          {showHidden && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {view.hidden_tools.map((tool) => (
                <Badge key={tool} variant="outline" className="text-xs font-mono">
                  {tool}
                </Badge>
              ))}
            </div>
          )}
        </div>
      )}
    </li>
  )
}
