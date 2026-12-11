import { useEffect, useMemo, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link as RouterLink, useNavigate, useParams } from 'react-router'
import { AlertTriangle, ArrowLeft, Loader2 } from 'lucide-react'
import { TASK_MODES, useWorkspaceStore, type TaskMode } from '@/stores/workspace-store'
import { LogOutput } from '@/components/common/LogOutput'
import { ChatModePane } from './ChatModePane'
import { computeBudgetStatus } from '../lib/budget-status'
import { useTaskTokenSummary } from '../api/use-task-token-summary'
import { resolvePrecommitConfig } from '../lib/precommit-config'
import { useProject } from '@/features/projects/api/use-project'
import { DevServerModePane } from './DevServerModePane'
import { FilesModePane } from './FilesModePane'
import { QualityModePane } from './QualityModePane'
import { FocusModeShell } from './FocusModeShell'
import { TaskHeaderStrip } from './TaskHeaderStrip'
import { VmPressureBanner } from './VmPressureBanner'
import { TaskInfoRow } from './TaskInfoRow'
import { WorkModeTabs, type DevServerPip, type WsState } from './WorkModeTabs'
import { LifecycleStrip } from './LifecycleStrip'
import type { VMStatusForDot } from './task-atoms'
import { useProjects } from '@/features/dashboard/api/use-projects'
import { useVMs } from '@/features/settings/vms/api/use-vms'
import { useDevServer } from '../api/use-dev-server'
import { useTask } from '../api/use-tasks'
import { useTaskWs } from '../api/use-task-ws'
import { TERMINAL_STATUSES } from '../lib/status-sets'
import { BACKEND_LABEL, isKnownBackendProvider } from '../lib/backend-label'
import { projectNameOrReason } from '../lib/task-display-label'
import type { Task, TaskStatus } from '@/types/api'
import { STATUS_VISUAL } from '../lib/status-visual'
import { cn } from '@/lib/utils'
import { useConnectionToast } from '@/lib/use-connection-toast'


// --------------------------------------------------------------------------- #
// TaskDetailPage — one task, filling the workspace's content column.          #
//                                                                             #
// Layout (top to bottom):                                                     #
//   TaskHeaderStrip  — "Tasks" back link, name, lifecycle, project + branch   #
//   TaskInfoRow      — "Details": VM, agent, base commit, stand path,         #
//                      timeline. Collapsed by default.                        #
//   WorkModeTabs     — Chat / Files & commit / Dev server / Quality, the      #
//                      chat connection state, the focus toggle                #
//   Mode area        — every mode pane stays mounted; only the active one is  #
//                      shown (display: none on the rest), so chat scroll and  #
//                      composer state survive a mode switch.                  #
//                                                                             #
// Focus mode replaces the three strips with one thin bar (FocusModeShell) so  #
// the chat takes almost the whole column.                                     #
// --------------------------------------------------------------------------- #


const POLL_INTERVAL_MS = 2_000


/** The mark on the Dev server tab, so the state shows without switching to
 *  it. No mark while there is no dev-server row (none started yet, or the
 *  backend has not answered). */
function devServerPip(status: string | undefined): DevServerPip | undefined {
  if (status === 'starting' || status === 'running' || status === 'crashed') return status
  return undefined
}


const KNOWN_MODES: ReadonlySet<string> = new Set(TASK_MODES)


function FetchingTask() {
  return (
    <div className="flex items-center gap-2 p-6 text-sm text-muted-foreground">
      <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin" /> Loading task…
    </div>
  )
}


function ChatNoticeBanner({ message }: { message: string }) {
  // Amber, not red: the chat can recover, and red is kept for a task that will
  // not run again (TaskErrorBanner). The message is prose written for the
  // reader, so it is NOT wrapped in LogOutput — that box means "a machine said
  // this", and mislabelling advice as output makes both harder to trust.
  return (
    <section
      data-testid="task-chat-notice-banner"
      role="status"
      className="flex shrink-0 items-start gap-2 border-b border-amber-500/40 bg-amber-500/10 px-4 py-2.5 text-sm sm:px-6"
    >
      <AlertTriangle aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-amber-600 dark:text-amber-400" />
      <div className="min-w-0 flex-1">
        <p className="font-medium text-amber-800 dark:text-amber-300">Chat</p>
        <p className="break-words text-foreground/80">{message}</p>
      </div>
    </section>
  )
}


function TaskErrorBanner({
  status,
  message,
}: {
  status: TaskStatus
  message: string
}) {
  // Renders the workflow-captured failure reason for terminal-by-failure
  // states (typically ``abandoned``). Without this banner the UI would
  // show a silent terminal pill with no explanation — see ADR/changelog
  // for the persisted error_message column (migration 018).
  return (
    <section
      data-testid="task-error-banner"
      role="alert"
      className="flex shrink-0 items-start gap-2 border-b border-destructive/40 bg-destructive/5 px-4 py-2.5 text-sm sm:px-6"
    >
      <AlertTriangle aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <p className="font-medium text-destructive">
          {STATUS_VISUAL[status].label} — the workflow could not start
        </p>
        <LogOutput tone="danger" className="max-h-40">
          {message}
        </LogOutput>
      </div>
    </section>
  )
}


function TaskNotFound({ id }: { id: string }) {
  return (
    <div className="m-4 flex items-start gap-2 rounded-lg border border-destructive/40 bg-destructive/5 p-4 text-sm sm:m-6">
      <AlertTriangle aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
      <div className="min-w-0">
        <p className="font-medium text-destructive">Could not load task</p>
        <p className="mt-1 break-words text-muted-foreground">
          Task <code className="font-mono text-xs">{id}</code> was not found, or the server did not answer.
        </p>
        <RouterLink
          to="/workspace"
          className="mt-3 inline-flex items-center gap-1 text-sm font-medium text-foreground underline-offset-4 hover:underline"
        >
          <ArrowLeft aria-hidden="true" className="h-4 w-4" />
          Back to tasks
        </RouterLink>
      </div>
    </div>
  )
}


export default function TaskDetailPage() {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const openTaskTab = useWorkspaceStore((s) => s.openTaskTab)
  const closeTaskTab = useWorkspaceStore((s) => s.closeTaskTab)

  // Per-task UI state — read via direct store key so a tab switch doesn't
  // bleed state across tasks. An unseen task lands in chat; a value that is
  // not one of TASK_MODES (an older snapshot) falls back to chat too.
  const taskMode = useWorkspaceStore((s): TaskMode => {
    const v = id ? s.taskModeByTaskId[id] : undefined
    return v && KNOWN_MODES.has(v) ? v : 'chat'
  })
  const setTaskMode = useWorkspaceStore((s) => s.setTaskMode)
  const focusMode = useWorkspaceStore((s) =>
    id ? s.taskFocusModeByTaskId[id] === true : false,
  )
  const setTaskFocusMode = useWorkspaceStore((s) => s.setTaskFocusMode)

  useEffect(() => {
    if (id) openTaskTab(id)
  }, [id, openTaskTab])

  const peekQuery = useTask(id)
  const isTerminal = peekQuery.data
    ? TERMINAL_STATUSES.has(peekQuery.data.status)
    : false

  const ws = useTaskWs(id)
  const tokenSummary = useTaskTokenSummary(id)
  const { data: task, isLoading, isError, error: taskError } = useTask(
    id,
    isTerminal ? undefined : POLL_INTERVAL_MS,
  )

  // Auto-close orphan tabs on a genuine 404 — see prior commentary on
  // distinguishing transient 5xx from a row that's actually gone.
  useEffect(() => {
    if (!id || !isError) return
    const httpStatus = (taskError as { response?: { status?: number } } | null)
      ?.response?.status
    if (httpStatus === 404) closeTaskTab(id)
  }, [id, isError, taskError, closeTaskTab])

  const projectsQuery = useProjects()
  const vmsQuery = useVMs()

  // Lightweight dev-server poll just for the tab's mark.  Called
  // unconditionally before any early returns so rules-of-hooks is
  // satisfied; the hook itself gates on truthy taskId.  Polls even
  // for terminal-status tasks because a crashed-then-abandoned task
  // may still have a dev_server row the UI should surface.  Loose
  // 60s steady-state cadence inside the hook keeps the cost flat.
  const devServerQuery = useDevServer(id, { enabled: Boolean(id) })
  const devServerMark = devServerPip(devServerQuery.data?.status)

  const project = useMemo(
    () =>
      task
        ? projectsQuery.data?.projects.find((p) => p.id === task.project_id)
        : undefined,
    [task, projectsQuery.data],
  )

  // T8.2.d.2.e — the project LIST omits ``settings`` (only GET single returns
  // it); fetch the full project so we can resolve the pre-commit defaults.
  const projectDetailQuery = useProject(task?.project_id)
  const precommitConfig = useMemo(
    () =>
      resolvePrecommitConfig(
        task?.backend_config?.precommit,
        projectDetailQuery.data?.settings?.precommit,
      ),
    [task?.backend_config?.precommit, projectDetailQuery.data?.settings?.precommit],
  )
  // Tier 2 — a ``provider=local`` project with no forge repo can't push/MR.
  // Prefer the authoritative single-project read; fall back to the list row.
  // ``undefined`` (nothing loaded yet) keeps the push station (safe default).
  const forgeProject = projectDetailQuery.data ?? project
  const forgeLinked = forgeProject
    ? (forgeProject.provider ?? 'local') !== 'local'
      && Boolean(forgeProject.provider_project_id)
    : undefined

  // No-reload reflection of a server-side Tier-1 auto-promotion. When the
  // task's clone settles (status past ``created``), the workflow may have
  // promoted a ``provider=local`` project to its forge (Path A). Our cached
  // project row still says "local", so the push station stays hidden. Refetch
  // the project ONCE per task — only when it currently looks unlinked — so the
  // conversion surfaces without the operator reloading the page. Self-limiting:
  // after the refetch reveals the forge, ``forgeLinked`` flips true and the
  // guard stops; if it stays local (Path B bundle), the per-task ref prevents
  // a refetch loop.
  const queryClient = useQueryClient()
  const reflectedForTask = useRef<string | null>(null)
  useEffect(() => {
    const projectId = task?.project_id
    const cloneSettled = Boolean(task && task.status !== 'created')
    if (
      cloneSettled && id && projectId && forgeLinked === false
      && reflectedForTask.current !== id
    ) {
      reflectedForTask.current = id
      void queryClient.invalidateQueries({ queryKey: ['project', projectId] })
      void queryClient.invalidateQueries({ queryKey: ['projects'] })
    }
  }, [task, id, forgeLinked, queryClient])

  const vm = useMemo(
    () =>
      task && task.vm_id
        ? vmsQuery.data?.vms.find((v) => v.id === task.vm_id)
        : undefined,
    [task, vmsQuery.data],
  )

  // A dropped socket is now recoverable rather than fatal, but it must still be
  // announced — the composer no longer greys out to signal it. Above the early
  // returns because hooks must run in the same order on every render; the
  // status guard keeps a task that is not chat-capable from toasting at all.
  const chatReady = task?.status === 'active' || task?.status === 'submitted'
  useConnectionToast(ws.isConnected && chatReady, {
    label: 'Task chat',
    disconnectWarn: chatReady,
  })

  if (isLoading || !id) return <FetchingTask />
  if (isError || !task) return <TaskNotFound id={id} />

  const rawProvider = task.backend_config?.provider
  const backendLabel: string = isKnownBackendProvider(rawProvider)
    ? BACKEND_LABEL[rawProvider]
    : typeof rawProvider === 'string' && rawProvider
      ? rawProvider
      : BACKEND_LABEL['claude-code']
  // Not the raw id when it does not resolve: a task is reachable by id across
  // companies (ownership decides, ADR-065), so an unresolved project means it
  // is not in the active company — say that instead of printing a UUID where a
  // name belongs. Same rule as the Workspace hub, one implementation.
  const projectLabel = projectNameOrReason(project?.name, projectsQuery.isPending)
  const vmLabel = vm?.name ?? (task.vm_id ? task.vm_id : 'VM deleted')
  const vmStatus: VMStatusForDot = vm
    ? vm.enrollment_status
    : task.vm_id
      ? 'unknown'
      : 'revoked'

  const taskFullName = projectLabel + ' · ' + task.branch

  // Token limits against what every turn of the task spent — the gateway's own figures, the ones
  // its gate refuses a turn by. A reached limit disables the composer (the gate would refuse the
  // turn anyway); the ChatStream header shows the readout and the banner.
  const budgetStatus = computeBudgetStatus(tokenSummary.data)

  // Deliberately NOT gated on `ws.isConnected`. Delivery no longer depends on
  // the socket being up — `sendMessage` falls back to REST — so gating the
  // composer on a React mirror of the socket state bought nothing and cost the
  // race that lost a message: the mirror lags the socket, so there is always a
  // window where the button is live and the transport is not. Let the send
  // decide; the ws pill still tells the operator what the socket is doing.
  const inputDisabled =
    !chatReady
    || ws.fatalError !== null
    || budgetStatus.level === 'exceeded'

  const wsState: WsState = !chatReady
    ? 'idle'
    : ws.fatalError
      ? 'lost'
      : ws.isConnected
        ? 'connected'
        : 'reconnecting'

  const handleAfterAbandon = () => {
    if (id) closeTaskTab(id)
    navigate('/workspace', { replace: true })
  }
  const handleAfterDelete = () => {
    if (id) closeTaskTab(id)
    navigate('/workspace', { replace: true })
  }

  // Focus mode is only meaningful in chat mode — switching to files
  // implicitly drops focus so the operator regains the commit bar.
  const inFocus = focusMode && taskMode === 'chat'
  const handleEnterFocus = () => setTaskFocusMode(id, true)
  const handleExitFocus = () => setTaskFocusMode(id, false)
  const handleModeChange = (next: TaskMode) => {
    setTaskMode(id, next)
    // Leaving chat to any other mode → drop focus.  Focus is a
    // chat-mode-only state (see ``inFocus`` derivation above); keeping
    // it set while away would re-engage focus the moment the user
    // returns to chat, which is surprising.
    if (next !== 'chat' && focusMode) setTaskFocusMode(id, false)
  }

  return (
    <div
      data-testid="task-detail-page"
      data-mode={taskMode}
      data-focus={inFocus ? 'on' : 'off'}
      className="h-full w-full flex flex-col overflow-hidden bg-background"
    >
      {inFocus ? (
        <FocusModeShell
          projectLabel={projectLabel}
          branch={task.branch}
          onExit={handleExitFocus}
        />
      ) : (
        <>
          {/* Disk pressure on the VM this task runs on. Above the header on
              purpose: it explains failures the task itself can only report as
              symptoms (2026-08-10 — a stand that could not build its stack). */}
          <VmPressureBanner vm={vm} />
          <TaskHeaderStrip
            taskId={task.id}
            taskFullName={taskFullName}
            taskName={task.name && task.name.trim() ? task.name.trim() : null}
            projectLabel={projectLabel}
            branch={task.branch}
            status={task.status}
            isTerminal={isTerminal}
            isPolling={!isTerminal}
            onRetryConnection={ws.fatalError ? ws.retry : undefined}
            onAfterAbandon={handleAfterAbandon}
            onAfterDelete={handleAfterDelete}
          />
          <TaskInfoRow
            taskId={task.id}
            vmLabel={vmLabel}
            vmStatus={vmStatus}
            backendLabel={backendLabel}
            branch={task.branch}
            baseCommit={task.base_commit}
            standPath={task.stand_path}
            createdAt={task.created_at}
            updatedAt={task.updated_at}
          />
          {task.error_message ? (
            <TaskErrorBanner
              status={task.status}
              message={task.error_message}
            />
          ) : null}
          <WorkModeTabs
            mode={taskMode}
            onModeChange={handleModeChange}
            wsState={wsState}
            devServerPip={devServerMark}
            onEnterFocus={handleEnterFocus}
          />
        </>
      )}

      {/* Chat-transport trouble. Rendered OUTSIDE the focus branch on purpose:
          focus mode hides every other strip, and the message the operator most
          needs — "your message did not go through" — used to be the one thing
          no screen showed. `ws.error` was written and never read. */}
      {ws.error ? <ChatNoticeBanner message={ws.error} /> : null}

      {/* Mode area — both panes always mounted; visibility flips via
          display: none. Preserves chat scroll + composer state across
          mode switches without unmount/remount thrash. */}
      <main className="flex-1 min-h-0 overflow-hidden">
        <div
          data-testid="chat-mode-slot"
          aria-hidden={taskMode !== 'chat'}
          className={cn(
            'h-full',
            taskMode === 'chat' ? 'block' : 'hidden',
          )}
        >
          <ChatModePane
            taskId={task.id}
            events={ws.events}
            isStreaming={ws.isStreaming}
            turnPhase={ws.turnPhase}
            turnStarted={ws.turnStarted}
            onSendMessage={(content, attachmentPaths) =>
              ws.sendMessage(content, attachmentPaths)
            }
            onStop={ws.cancel}
            onAnswerPermission={ws.answerPermission}
            onAnswerQuestion={ws.answerQuestion}
            permissionResolutions={ws.permissionResolutions}
            questionResolutions={ws.questionResolutions}
            inputDisabled={inputDisabled}
            tokenSummary={tokenSummary.data}
            hasMoreBefore={ws.hasMoreBefore}
            totalCount={ws.totalCount}
            onLoadEarlier={ws.loadEarlier}
          />
        </div>
        <div
          data-testid="files-mode-slot"
          aria-hidden={taskMode !== 'files'}
          className={cn(
            'h-full',
            taskMode === 'files' ? 'block' : 'hidden',
          )}
        >
          <FilesModePane
            taskId={task.id}
            branch={task.branch}
            defaultTargetBranch={project?.default_branch || 'main'}
            precommitConfig={precommitConfig}
            forgeLinked={forgeLinked}
            projectId={task.project_id}
            // Don't poll the diff/enrichment endpoints while the files
            // pane is hidden — the chat mode shouldn't trigger
            // background gateway traffic.
            active={taskMode === 'files'}
          />
        </div>
        <div
          data-testid="devserver-mode-slot"
          aria-hidden={taskMode !== 'devserver'}
          className={cn(
            'h-full',
            taskMode === 'devserver' ? 'block' : 'hidden',
          )}
        >
          <DevServerModePane
            taskId={task.id}
            vmId={task.vm_id}
            // Polling stops when the tab is hidden — the small always-on
            // ``devServerQuery`` higher up keeps the tab's mark fresh
            // without the pane needing to stay subscribed.
            active={taskMode === 'devserver'}
          />
        </div>
        <div
          data-testid="quality-mode-slot"
          aria-hidden={taskMode !== 'quality'}
          className={cn(
            'h-full',
            taskMode === 'quality' ? 'block' : 'hidden',
          )}
        >
          <QualityModePane
            taskId={task.id}
            // Polling only runs while the quality tab is visible.
            active={taskMode === 'quality'}
          />
        </div>
      </main>
    </div>
  )
}


// Re-exports — keep call sites pointing at TaskDetailPage working.
export { LifecycleStrip }
export { TERMINAL_STATUSES } from '../lib/status-sets'
export type { Task as TaskShape }
