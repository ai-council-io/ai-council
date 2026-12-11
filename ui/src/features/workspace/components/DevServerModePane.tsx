import { useState } from 'react'

import { ExternalLink, Loader2, Play, RotateCcw, Square } from 'lucide-react'
import { toast } from 'sonner'

import {
  useDevServer,
  useStartDevServer,
  useStopDevServer,
} from '@/features/workspace/api/use-dev-server'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { cn } from '@/lib/utils'
import type { DevServerResponse, DevServerStatus } from '@/types/api'
import { extractApiError } from '@/lib/api-errors'

// --------------------------------------------------------------------------- #
// DevServerModePane — third tab on the workspace task detail page (T10.5).   #
//                                                                             #
// State machine surfaced to the operator:                                    #
//                                                                             #
//   not_registered → [Start dialog] → starting → running → [Stop] → stopped #
//                                                ↓                          #
//                                              crashed (with error_message) #
//                                                                             #
// Polling cadence comes from useDevServer (2s while ``starting``, 60s in    #
// steady states).  Iframe sandbox is intentionally tight — we don't trust   #
// dev-server output to be benign.                                            #
// --------------------------------------------------------------------------- #


export interface DevServerModePaneProps {
  taskId: string
  /** vm_id from the task row — passed down because Start/Stop both
   *  need it on the wire (symmetric with the backend's vm_id query
   *  param on DELETE / vm_id field on POST). */
  vmId: string
  /** Render gate — when false, the GET hook is disabled and no
   *  polling fires.  Set from the parent based on tab visibility. */
  active: boolean
}


export function DevServerModePane({
  taskId, vmId, active,
}: DevServerModePaneProps) {
  const { data, isLoading, isError, error } = useDevServer(
    taskId, { enabled: active },
  )
  const [showStartDialog, setShowStartDialog] = useState(false)
  const startMutation = useStartDevServer()
  const stopMutation = useStopDevServer()

  // Stable handlers so the component re-renders don't break Dialog focus
  // management.  Both mutations surface failures via sonner toast — silent
  // failures here would leave the operator clicking buttons with no
  // feedback.
  //
  // T10.4.followup-e: 409 carries a distinct UX from 5xx — it means a
  // lifecycle op is in flight, NOT a server failure.  The toast title is
  // different and the variant is the neutral "info" sonner toast so it
  // doesn't read as a hard error in monitoring screenshots.
  const handleStart = (command: string, env: Record<string, string>) => {
    setShowStartDialog(false)
    startMutation.mutate(
      { task_id: taskId, vm_id: vmId, command, env },
      {
        onError: (err) => {
          if (isConflictError(err)) {
            toast.info('Dev server operation in progress', {
              description: extractErrorMessage(err),
            })
            return
          }
          toast.error('Failed to start dev server', {
            description: extractErrorMessage(err),
          })
        },
      },
    )
  }
  const handleStop = () => {
    stopMutation.mutate(
      { task_id: taskId, vm_id: vmId },
      {
        onError: (err) => {
          if (isConflictError(err)) {
            toast.info('Dev server operation in progress', {
              description: extractErrorMessage(err),
            })
            return
          }
          toast.error('Failed to stop dev server', {
            description: extractErrorMessage(err),
          })
        },
      },
    )
  }

  // Error check FIRST — TanStack reports isError=true with !data, so a
  // "loading || !data" branch would swallow the error path.  Order
  // matters: show the error before the fallback loading state.
  if (isError) {
    const msg = extractApiError(error, 'Unknown error')
    return (
      <PaneShell>
        <EmptyState
          message={`Failed to fetch dev-server state: ${msg}`}
          testid="dev-server-error"
        />
      </PaneShell>
    )
  }
  if (isLoading || !data) {
    return (
      <PaneShell>
        <EmptyState
          message="Loading dev-server state…"
          testid="dev-server-loading"
        />
      </PaneShell>
    )
  }

  return (
    <PaneShell>
      <DevServerHeader
        data={data}
        canStart={!startMutation.isPending && CAN_START.has(data.status)}
        canStop={!stopMutation.isPending && CAN_STOP.has(data.status)}
        startBusy={startMutation.isPending}
        stopBusy={stopMutation.isPending}
        onStartClick={() => setShowStartDialog(true)}
        onStopClick={handleStop}
      />
      <EntrypointsBar data={data} />
      <DevServerBody data={data} />
      <StartDevServerDialog
        open={showStartDialog}
        onClose={() => setShowStartDialog(false)}
        onStart={handleStart}
      />
    </PaneShell>
  )
}


// --------------------------------------------------------------------------- #
// Subcomponents                                                              #
// --------------------------------------------------------------------------- #


const CAN_START = new Set<DevServerStatus>([
  'not_registered', 'stopped', 'crashed',
])
// T10.4.followup-e: ``starting`` removed — Stop during the 5s
// bind-verification window is rejected at the orchestrator pre-flight
// check anyway (FAILED_PRECONDITION → 409), and disabling the button
// gives the operator a clearer visual cue ("wait, current op is
// finishing") than an enabled button + toast on click.  ``running`` and
// ``crashed`` remain Stop-eligible (the latter cleans up the leftover
// state row + Caddy route).
const CAN_STOP = new Set<DevServerStatus>(['running', 'crashed'])


function PaneShell({ children }: { children: React.ReactNode }) {
  return (
    <div
      data-testid="dev-server-mode-pane"
      className="flex h-full flex-col overflow-hidden bg-background"
    >
      {children}
    </div>
  )
}


function DevServerHeader({
  data, canStart, canStop, startBusy, stopBusy,
  onStartClick, onStopClick,
}: {
  data: DevServerResponse
  canStart: boolean
  canStop: boolean
  startBusy: boolean
  stopBusy: boolean
  onStartClick: () => void
  onStopClick: () => void
}) {
  return (
    <div
      className={cn(
        'shrink-0 border-b bg-muted/20',
        'flex flex-wrap items-center justify-between gap-x-3 gap-y-2 px-4 py-2',
      )}
    >
      <div className="flex min-w-0 items-center gap-3">
        <StatusPill status={data.status} />
        <DevServerMeta data={data} />
      </div>
      <div className="flex shrink-0 items-center gap-2">
        {data.status === 'running' && data.preview_url && (
          <a
            href={data.preview_url}
            target="_blank"
            rel="noopener noreferrer"
            data-testid="dev-server-open-new-tab"
            className={cn(
              'inline-flex h-8 items-center gap-1.5 rounded-md border bg-background px-3 text-xs font-medium',
              'text-muted-foreground transition-colors hover:bg-muted/40 hover:text-foreground',
            )}
          >
            <ExternalLink className="h-3.5 w-3.5" />
            Open
          </a>
        )}
        {canStop && (
          <Button
            size="sm"
            variant="outline"
            onClick={onStopClick}
            disabled={stopBusy}
            data-testid="dev-server-stop-btn"
          >
            <Square />
            {stopBusy ? 'Stopping…' : 'Stop'}
          </Button>
        )}
        {canStart && (
          <Button
            size="sm"
            onClick={onStartClick}
            disabled={startBusy}
            data-testid="dev-server-start-btn"
          >
            {data.status === 'crashed' ? <RotateCcw /> : <Play />}
            {startBusy
              ? 'Starting…'
              : data.status === 'crashed'
                ? 'Restart'
                : 'Start'}
          </Button>
        )}
      </div>
    </div>
  )
}


const STATUS_COLOR: Record<DevServerStatus, string> = {
  not_registered: 'bg-muted text-muted-foreground',
  starting: 'bg-amber-500/15 text-amber-700 dark:text-amber-400',
  running: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-400',
  stopped: 'bg-muted text-muted-foreground',
  crashed: 'bg-destructive/15 text-destructive',
}

const STATUS_LABEL: Record<DevServerStatus, string> = {
  not_registered: 'No dev server',
  starting: 'Starting',
  running: 'Running',
  stopped: 'Stopped',
  crashed: 'Crashed',
}


function StatusPill({ status }: { status: DevServerStatus }) {
  return (
    <span
      data-testid={`dev-server-status-${status}`}
      className={cn(
        'inline-flex shrink-0 items-center gap-1.5 rounded-md px-2 py-0.5 text-xs font-medium',
        STATUS_COLOR[status],
      )}
    >
      {status === 'starting' && (
        <span
          aria-hidden="true"
          className="inline-block h-1.5 w-1.5 rounded-full bg-amber-500 animate-pulse"
        />
      )}
      {status === 'running' && (
        <span
          aria-hidden="true"
          className="inline-block h-1.5 w-1.5 rounded-full bg-emerald-500"
        />
      )}
      {STATUS_LABEL[status]}
    </span>
  )
}


function DevServerMeta({ data }: { data: DevServerResponse }) {
  if (data.status === 'not_registered') {
    return (
      <span className="truncate text-xs text-muted-foreground">
        Nothing is running on the VM — Start launches one.
      </span>
    )
  }
  const parts: string[] = []
  if (data.port > 0) parts.push(`:${data.port}`)
  if (data.pid > 0) parts.push(`pid ${data.pid}`)
  if (
    (data.status === 'stopped' || data.status === 'crashed')
    && data.exit_code !== 0
  ) {
    parts.push(`exit ${data.exit_code}`)
  }
  return (
    <span
      data-testid="dev-server-meta"
      className="truncate font-mono text-xs text-muted-foreground"
    >
      {parts.join(' · ')}
    </span>
  )
}


function EntrypointsBar({ data }: { data: DevServerResponse }) {
  // Model B (sysbox) preview only — host-mode rows have no entrypoints, so the
  // bar is absent and the pane is unchanged. Lists every web service the worker
  // brought up in its container; the ``primary`` one is what the preview iframe
  // / open-link points at (the others are listed for context — per-service
  // preview routing is a follow-up).
  if (!data.entrypoints || data.entrypoints.length === 0) return null
  return (
    <div
      data-testid="dev-server-entrypoints"
      className={cn(
        'shrink-0 border-b',
        'flex items-center gap-2 overflow-x-auto px-4 py-1.5 text-xs',
      )}
    >
      <span className="shrink-0 font-medium text-muted-foreground">Services</span>
      {data.entrypoints.map((e) => (
        <span
          key={`${e.service}:${e.port}`}
          data-testid={`dev-server-entrypoint-${e.service}`}
          title={`${e.service} (container port ${e.port}${e.path && e.path !== '/' ? `, ${e.path}` : ''})`}
          className={cn(
            'inline-flex shrink-0 items-center gap-1 rounded-md border px-2 py-0.5',
            e.primary
              ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400'
              : 'border-border/60 text-muted-foreground',
          )}
        >
          {e.primary && (
            <span className="text-[11px] font-semibold">Live</span>
          )}
          <span className="font-medium">{e.name || e.service}</span>
          <span className="font-mono opacity-70">:{e.port}</span>
        </span>
      ))}
      {data.container_host && (
        <span className="ml-auto shrink-0 text-muted-foreground">
          via {data.container_host}
        </span>
      )}
    </div>
  )
}


function DevServerBody({ data }: { data: DevServerResponse }) {
  if (data.status === 'running' && data.preview_url) {
    return (
      <div className="flex-1 min-h-0 overflow-hidden bg-muted/5">
        <iframe
          // ``key`` forces a clean remount when the URL changes —
          // without it React reuses the same iframe DOM element and
          // the embedded page can end up showing stale content
          // after Restart (new dev-server on a different port,
          // same task_id, same react element).  The url contains the
          // task_id + domain so it's stable for the lifetime of a
          // single dev-server registration.
          key={data.preview_url}
          src={data.preview_url}
          title={`Dev server preview for task ${data.task_id}`}
          data-testid="dev-server-iframe"
          // sandbox restricts what the embedded page can do — we don't
          // trust dev-server output to be benign even though it's the
          // operator's own code; defence-in-depth keeps a runaway
          // script from poking at the parent UI.  ``allow-scripts``
          // is required for any modern SPA to render at all.
          sandbox="allow-scripts allow-same-origin allow-forms allow-popups"
          className="h-full w-full border-0"
        />
      </div>
    )
  }
  if (data.status === 'starting') {
    return (
      <div className="flex-1 flex items-center justify-center">
        <div
          data-testid="dev-server-starting-state"
          className="flex items-center gap-2 text-center text-sm text-muted-foreground"
        >
          <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin" />
          Starting the server and waiting for its port (about 5 s)…
        </div>
      </div>
    )
  }
  if (data.status === 'crashed' && data.error_message) {
    return (
      <div className="flex-1 overflow-auto p-4">
        <div
          data-testid="dev-server-crashed-state"
          className="max-w-2xl rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-destructive"
        >
          <div className="mb-1 text-sm font-medium">The dev server crashed</div>
          <div className="whitespace-pre-wrap font-mono text-xs wrap-anywhere">
            {data.error_message}
          </div>
        </div>
      </div>
    )
  }
  if (data.status === 'stopped') {
    return (
      <div className="flex-1 flex items-center justify-center">
        <div className="text-center text-sm text-muted-foreground">
          The dev server is stopped — Start runs it again.
        </div>
      </div>
    )
  }
  return (
    <div className="flex-1 flex items-center justify-center">
      <EmptyState
        message="Start runs this task's dev server on its VM and shows it here."
        testid="dev-server-empty"
      />
    </div>
  )
}


function EmptyState({
  message, testid,
}: { message: string; testid: string }) {
  return (
    <p
      data-testid={testid}
      className="max-w-md px-4 text-center text-sm text-muted-foreground"
    >
      {message}
    </p>
  )
}


// --------------------------------------------------------------------------- #
// Start dialog                                                               #
// --------------------------------------------------------------------------- #


function StartDevServerDialog({
  open, onClose, onStart,
}: {
  open: boolean
  onClose: () => void
  onStart: (command: string, env: Record<string, string>) => void
}) {
  const [command, setCommand] = useState('')
  const [envText, setEnvText] = useState('')
  const [envError, setEnvError] = useState('')

  const handleSubmit = () => {
    if (!command.trim()) return
    let env: Record<string, string> = {}
    const trimmed = envText.trim()
    if (trimmed) {
      try {
        env = parseEnvText(trimmed)
      } catch (e) {
        setEnvError(e instanceof Error ? e.message : 'Failed to parse env')
        return
      }
    }
    setEnvError('')
    onStart(command.trim(), env)
    // Reset for next open.
    setCommand('')
    setEnvText('')
  }

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-lg" data-testid="dev-server-start-dialog">
        <DialogHeader>
          <DialogTitle>Start dev server</DialogTitle>
          <DialogDescription>
            Spawns a long-running subprocess in the task working
            directory on the assigned VM. AI Council allocates the port —
            omit a PORT env var unless the command specifically needs
            one (a mismatch will fail the start).
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div>
            <Label htmlFor="dev-server-cmd">Command</Label>
            <Input
              id="dev-server-cmd"
              data-testid="dev-server-cmd-input"
              placeholder="npm run dev"
              value={command}
              onChange={(e) => setCommand(e.target.value)}
              autoFocus
              className="font-mono"
            />
          </div>
          <div>
            <Label htmlFor="dev-server-env">
              Environment variables (optional, KEY=value per line)
            </Label>
            <Textarea
              id="dev-server-env"
              data-testid="dev-server-env-input"
              placeholder={'NODE_ENV=development\nDEBUG=app:*'}
              value={envText}
              onChange={(e) => setEnvText(e.target.value)}
              rows={4}
              className="font-mono text-xs"
            />
            {envError && (
              <p
                data-testid="dev-server-env-error"
                className="text-destructive text-xs mt-1"
              >
                {envError}
              </p>
            )}
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button
            onClick={handleSubmit}
            disabled={!command.trim()}
            data-testid="dev-server-start-confirm"
          >
            Start
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}


/** Pull the most useful single-line message out of a mutation error.
 *  Axios-shaped errors carry the gateway's response.data.detail string
 *  (FastAPI default) which is what the operator actually needs to see;
 *  raw ``error.message`` is usually just "Request failed with status
 *  code 409" which is unhelpful on its own.  Falls back to the message
 *  field for non-axios errors. */
function extractErrorMessage(err: unknown): string {
  if (err && typeof err === 'object') {
    const maybeAxios = err as {
      response?: { data?: { detail?: string } | string }
      message?: string
    }
    const detail = maybeAxios.response?.data
    if (typeof detail === 'object' && detail && typeof detail.detail === 'string') {
      return detail.detail
    }
    if (typeof detail === 'string' && detail) return detail
    if (maybeAxios.message) return maybeAxios.message
  }
  return 'Unknown error'
}


/** Detect HTTP 409 from axios errors so the dev-server mutation handlers
 *  can show an informational toast ("operation in progress") distinct
 *  from a hard-error toast.  Used for T10.4.followup-e's
 *  FAILED_PRECONDITION cross-op-collision mapping. */
function isConflictError(err: unknown): boolean {
  if (err && typeof err === 'object') {
    const maybeAxios = err as { response?: { status?: number } }
    return maybeAxios.response?.status === 409
  }
  return false
}


/** Parse a free-form KEY=value\n... textarea into a record.  Throws
 *  with a human-readable message on malformed lines so the dialog
 *  can surface the error inline instead of silently dropping bad
 *  rows.  Comments and blank lines tolerated. */
function parseEnvText(text: string): Record<string, string> {
  const env: Record<string, string> = {}
  const lines = text.split('\n')
  for (let i = 0; i < lines.length; i++) {
    const raw = lines[i].trim()
    if (!raw || raw.startsWith('#')) continue
    const eqIdx = raw.indexOf('=')
    if (eqIdx <= 0) {
      throw new Error(
        `Line ${i + 1}: expected KEY=value, got ${JSON.stringify(raw)}`,
      )
    }
    const key = raw.slice(0, eqIdx).trim()
    const value = raw.slice(eqIdx + 1).trim()
    if (!/^[A-Z_][A-Z0-9_]*$/i.test(key)) {
      throw new Error(
        `Line ${i + 1}: invalid env var name ${JSON.stringify(key)}`,
      )
    }
    env[key] = value
  }
  return env
}


export default DevServerModePane
