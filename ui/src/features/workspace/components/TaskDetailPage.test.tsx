import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useWorkspaceStore } from '@/stores/workspace-store'
import type { Task } from '@/types/api'

// ---------------------------------------------------------------------------
// Hoisted mock state (vi.mock callbacks run before module init).
// ---------------------------------------------------------------------------

const mockUseTaskState: { data: Task | undefined; isLoading: boolean; isError: boolean } = {
  data: undefined,
  isLoading: false,
  isError: false,
}

const mockAbandon = { mutateAsync: vi.fn(), isPending: false }
const mockDelete = { mutateAsync: vi.fn(), isPending: false }
const mockRename = { mutateAsync: vi.fn(), isPending: false }
const mockNavigate = vi.fn()

vi.mock('react-router', async () => {
  const actual = await vi.importActual<typeof import('react-router')>('react-router')
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  }
})

// Workspace store is intentionally NOT mocked — TileBar /
// ThreePaneLayout / WorkspaceLayout all read distinct slices
// (``threePaneSizes``, ``rightPanelOpen``, ``openTaskIds``) and a
// partial mock fails them with "Cannot read property 'X' of
// undefined". Tests instead spy on the real store's actions before
// each render and assert via ``useWorkspaceStore.getState()``.

vi.mock('../api/use-tasks', () => ({
  useTask: () => mockUseTaskState,
  useAbandonTask: () => mockAbandon,
  useDeleteTask: () => mockDelete,
  useRenameTask: () => mockRename,
  // T8.2.c CommitBottomBar mounts in TaskDetailPage and reads this hook;
  // tests don't exercise the bottom bar here so a quiescent stub is fine.
  useSuggestCommitMessage: () => ({
    mutate: vi.fn(),
    isPending: false,
    isError: false,
    isSuccess: false,
    data: undefined,
    error: null,
  }),
  // T8.2.d.1.d Commit button wiring — same quiescent stub.
  useCommitTask: () => ({
    mutate: vi.fn(),
    isPending: false,
    isError: false,
    isSuccess: false,
    data: undefined,
    error: null,
  }),
  // T8.3.5.b.2 Push button wiring — same quiescent stub.  Tests that
  // exercise the push flow live in CommitBottomBar.test.tsx.
  useTaskPush: () => ({
    mutate: vi.fn(),
    mutateAsync: vi.fn(),
    isPending: false,
    isError: false,
    isSuccess: false,
    data: undefined,
    error: null,
  }),
  // T8.4 Create MR wiring — same quiescent stub.  Tests that exercise
  // the create-mr flow live in CommitBottomBar.test.tsx /
  // CreateMRDialog.test.tsx.
  useCreateMRTask: () => ({
    mutate: vi.fn(),
    mutateAsync: vi.fn(),
    isPending: false,
    isError: false,
    isSuccess: false,
    data: undefined,
    error: null,
  }),
  // Re-export the real error class via a stub so `instanceof`
  // checks in CommitBottomBar's push handler discriminate correctly.
  PushPolicyViolationError: class PushPolicyViolationError extends Error {
    detail: { type: string; reasons: string[]; message: string }
    constructor(detail: { type: string; reasons: string[]; message: string }) {
      super(detail.message)
      this.name = 'PushPolicyViolationError'
      this.detail = detail
    }
  },
}))

vi.mock('@/features/dashboard/api/use-projects', () => ({
  useProjects: () => ({
    data: {
      projects: [
        { id: 'p1', name: 'Alpha Project', languages: [], repository_url: null },
      ],
    },
  }),
}))

vi.mock('@/features/settings/vms/api/use-vms', () => ({
  useVMs: () => ({
    data: {
      vms: [
        {
          id: 'vm1',
          user_id: 'u1',
          name: 'dev-laptop',
          enrollment_status: 'online',
          first_connected_at: 0,
          last_seen_at: 0,
          revoked_at: 0,
          metadata: {},
          created_at: 0,
        },
      ],
    },
  }),
}))

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

// The chat transport is stubbed so the page's reaction to connection state is
// steerable from a test — the real hook would open a socket jsdom cannot serve.
const { mockWs } = vi.hoisted(() => ({
  mockWs: {
    events: [] as unknown[],
    isStreaming: false,
    turnPhase: 'idle',
    isConnected: true,
    error: null as string | null,
    fatalError: null as { message: string; code: string } | null,
    warnings: [] as unknown[],
    rateLimit: null,
    permissionResolutions: {},
    questionResolutions: {},
    sendMessage: vi.fn(),
    cancel: vi.fn(),
    answerPermission: vi.fn(),
    answerQuestion: vi.fn(),
    retry: vi.fn(),
  },
}))

vi.mock('../api/use-task-ws', () => ({ useTaskWs: () => mockWs }))

// Now import the page (after the mocks are registered).
import TaskDetailPage, { LifecycleStrip } from './TaskDetailPage'
import { FORWARD_CHAIN, FORWARD_INDEX } from '../lib/task-lifecycle'


function withRouter(node: React.ReactNode, taskId = 'task-1') {
  // FilesModePane (always-mounted by TaskDetailPage's display-none
  // mode switcher) calls useTaskDiff/useTaskDiffEnrichment which
  // need a QueryClientProvider in the tree even when ``enabled=false``
  // suppresses the actual fetch.  One client per render isolates
  // test cases.
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/workspace/tasks/${taskId}`]}>
        <Routes>
          <Route path="/workspace/tasks/:id" element={node} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  )
}


function makeTask(overrides: Partial<Task> = {}): Task {
  return {
    id: 'task-1',
    user_id: 'u1',
    project_id: 'p1',
    vm_id: 'vm1',
    branch: 'feat/foo',
    base_commit: '',
    stand_path: '',
    status: 'created',
    backend_config: { provider: 'claude-code' },
    created_at: Math.floor(Date.now() / 1000) - 60,  // 1 min ago
    updated_at: Math.floor(Date.now() / 1000) - 5,
    name: null,
    error_message: null,
    mr_provider_id: '',
    mr_state: '',
    mr_web_url: '',
    mr_target_branch: '',
    mr_last_polled_at: 0,
    ...overrides,
  }
}


beforeEach(() => {
  mockUseTaskState.data = undefined
  mockUseTaskState.isLoading = false
  mockUseTaskState.isError = false
  delete (mockUseTaskState as { error?: unknown }).error
  mockAbandon.mutateAsync = vi.fn().mockResolvedValue({ workflow_id: 'wf-1' })
  mockAbandon.isPending = false
  mockDelete.mutateAsync = vi.fn().mockResolvedValue(undefined)
  mockDelete.isPending = false
  mockRename.mutateAsync = vi.fn().mockResolvedValue(undefined)
  mockRename.isPending = false
  mockNavigate.mockClear()
  // Per-task UI maps (taskMode / taskInfoOpen / focus) survive across
  // tests inside the same Vitest worker; reset before each so default
  // chat-mode + collapsed-info expectations hold deterministically.
  useWorkspaceStore.getState().resetTabs()
  mockWs.isConnected = true
  mockWs.error = null
  mockWs.fatalError = null
})


// Open the [⋯ more] dropdown. Radix's DropdownMenuTrigger reacts to
// pointerdown (not click), so we dispatch the canonical pointer
// sequence + a click so the trigger reaches its open state in jsdom.
function openMoreMenu() {
  const trigger = screen.getByTestId('task-more-menu-trigger')
  fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' })
  fireEvent.pointerUp(trigger, { button: 0, pointerType: 'mouse' })
  fireEvent.click(trigger, { button: 0 })
}


// Click the disclosure to expand the collapsible task-info row so its
// FactSlabs + stand-path + timeline become queryable.
function expandTaskInfo() {
  fireEvent.click(screen.getByTestId('task-info-toggle'))
}


afterEach(() => {
  vi.clearAllMocks()
})


// ---------------------------------------------------------------------------
// LifecycleStrip render math (already covered, kept for regression)
// ---------------------------------------------------------------------------


describe('FORWARD_CHAIN', () => {
  it('lists exactly 6 forward-chain states in canonical order', () => {
    expect(FORWARD_CHAIN.map((c) => c.status)).toEqual([
      'created',
      'analyzing',
      'active',
      'submitted',
      'completed',
      'archived',
    ])
  })

  it('names each step the way the status badge names the same state', () => {
    // A step and a status are the same word everywhere a task is shown.
    expect(FORWARD_CHAIN.map((c) => c.label)).toEqual([
      'Created', 'Analyzing', 'Active', 'Submitted', 'Completed', 'Archived',
    ])
  })
})


describe('FORWARD_INDEX', () => {
  it('places forward-chain states in [0..5]', () => {
    expect(FORWARD_INDEX.created).toBe(0)
    expect(FORWARD_INDEX.analyzing).toBe(1)
    expect(FORWARD_INDEX.active).toBe(2)
    expect(FORWARD_INDEX.submitted).toBe(3)
    expect(FORWARD_INDEX.completed).toBe(4)
    expect(FORWARD_INDEX.archived).toBe(5)
  })

  it('returns -1 for off-chain states (abandoned, deleted)', () => {
    expect(FORWARD_INDEX.abandoned).toBe(-1)
    expect(FORWARD_INDEX.deleted).toBe(-1)
  })
})


describe('LifecycleStrip', () => {
  it('renders all 6 forward-chain labels', () => {
    render(<MemoryRouter><LifecycleStrip status="active" /></MemoryRouter>)
    for (const cell of FORWARD_CHAIN) {
      expect(screen.getByText(cell.label)).toBeInTheDocument()
    }
  })

  it('names the steps in sentence case, without step numbers', () => {
    render(<MemoryRouter><LifecycleStrip status="active" /></MemoryRouter>)
    expect(screen.getByText('Created')).toBeInTheDocument()
    expect(screen.queryByText(/^0\d$/)).toBeNull()
  })

  it('marks the current step for assistive tech', () => {
    render(<MemoryRouter><LifecycleStrip status="active" /></MemoryRouter>)
    expect(screen.getByText('Active').closest('[aria-current="step"]')).not.toBeNull()
  })

  it('shows abandoned side branch when status=abandoned', () => {
    render(<MemoryRouter><LifecycleStrip status="abandoned" /></MemoryRouter>)
    expect(screen.getByText('Abandoned')).toBeInTheDocument()
    expect(screen.getByText('Created')).toBeInTheDocument()
  })

  it('shows abandoned side branch when status=deleted', () => {
    render(<MemoryRouter><LifecycleStrip status="deleted" /></MemoryRouter>)
    expect(screen.getByText('Deleted')).toBeInTheDocument()
  })

  it('does not render side branch on a forward-chain state', () => {
    render(<MemoryRouter><LifecycleStrip status="active" /></MemoryRouter>)
    expect(screen.queryByText('Abandoned')).not.toBeInTheDocument()
    expect(screen.queryByText('Deleted')).not.toBeInTheDocument()
  })
})


// ---------------------------------------------------------------------------
// Page-level tests
// ---------------------------------------------------------------------------


describe('TaskDetailPage', () => {
  describe('loading + error states', () => {
    it('shows fetching shell while loading', () => {
      mockUseTaskState.isLoading = true
      render(withRouter(<TaskDetailPage />))
      expect(screen.getByText(/loading task/i)).toBeInTheDocument()
    })

    it('shows not-found when query errors', () => {
      mockUseTaskState.isError = true
      render(withRouter(<TaskDetailPage />))
      expect(screen.getByText(/could not load task/i)).toBeInTheDocument()
      // The way back is the task list, not the project dashboard.
      expect(screen.getByRole('link', { name: /back to tasks/i }).getAttribute('href')).toBe('/workspace')
    })
  })

  describe('happy render', () => {
    it('renders project name + branch + lifecycle strip', () => {
      mockUseTaskState.data = makeTask({ status: 'analyzing' })
      render(withRouter(<TaskDetailPage />))
      expect(screen.getByText('Alpha Project')).toBeInTheDocument()
      // ``feat/foo`` shows up in both header subtitle and the fact slab.
      expect(screen.getAllByText('feat/foo').length).toBeGreaterThanOrEqual(1)
      // Lifecycle cells are rendered.
      const stepper = screen.getByTestId('task-lifecycle')
      expect(within(stepper).getByText('Analyzing')).toBeInTheDocument()
      expect(within(stepper).getByText('Archived')).toBeInTheDocument()
    })

    it('leads back to the task list, not to the project dashboard', () => {
      // "← back" once pointed at `/` — the Projects page — from inside a task.
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      const back = screen.getByRole('link', { name: /^tasks$/i })
      expect(back.getAttribute('href')).toBe('/workspace')
    })

    it('gives a phone one status line instead of the six-step strip', () => {
      // jsdom applies no CSS — this pins which element belongs to which width;
      // ui/e2e/mobile.spec.ts measures the page on a phone.
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      expect(screen.getByTestId('task-lifecycle').parentElement!.className).toMatch(/\bhidden\b.*\bmd:flex\b|\bmd:flex\b.*\bhidden\b/)
      const phone = screen.getByTestId('task-status-phone')
      expect(phone.className).toMatch(/\bmd:hidden\b/)
      expect(phone).toHaveTextContent('Active')
      expect(phone).toHaveTextContent('step 3 of 6')
    })

    it('names the work modes in plain words', () => {
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      expect(screen.getByTestId('work-mode-tab-chat')).toHaveTextContent(/^Chat/)
      expect(screen.getByTestId('work-mode-tab-files')).toHaveTextContent(/^Files & commit/)
      expect(screen.getByTestId('work-mode-tab-devserver')).toHaveTextContent(/^Dev server/)
      expect(screen.getByTestId('work-mode-tab-quality')).toHaveTextContent(/^Quality/)
    })

    it('lets the mode tabs scroll inside their own strip on a narrow screen', () => {
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      const list = screen.getByRole('tablist', { name: /work mode/i })
      expect(list.className).toMatch(/\boverflow-x-auto\b/)
      for (const tab of within(list).getAllByRole('tab')) expect(tab.className).toMatch(/\bshrink-0\b/)
    })

    it('shows polling indicator on non-terminal status', () => {
      mockUseTaskState.data = makeTask({ status: 'analyzing' })
      render(withRouter(<TaskDetailPage />))
      expect(screen.getByTestId('task-auto-refresh')).toBeInTheDocument()
    })

    it('hides polling indicator on terminal status', () => {
      mockUseTaskState.data = makeTask({ status: 'archived' })
      render(withRouter(<TaskDetailPage />))
      expect(screen.queryByTestId('task-auto-refresh')).not.toBeInTheDocument()
    })

    it('renders em-dash placeholders for empty stand_path + base_commit', () => {
      mockUseTaskState.data = makeTask({ status: 'created' })
      render(withRouter(<TaskDetailPage />))
      // After the redesign the deeper metadata lives in a collapsible
      // row — open it so the base_commit FactRow + stand_path block are
      // mounted in the DOM.
      expandTaskInfo()
      const placeholders = screen.getAllByText(/not cloned yet/i)
      expect(placeholders.length).toBeGreaterThanOrEqual(2)
    })
  })

  describe('action button visibility', () => {
    it('shows abandon action on non-terminal status (inside more menu)', () => {
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      // The destructive-yet-rare actions live behind a `⋯ more` menu now
      // — collapsed by default. Open it before asserting visibility.
      openMoreMenu()
      expect(screen.getByRole('button', { name: /abandon/i })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /^delete$/i })).not.toBeInTheDocument()
    })

    it('shows delete action only on terminal status (inside more menu)', () => {
      mockUseTaskState.data = makeTask({ status: 'archived' })
      render(withRouter(<TaskDetailPage />))
      openMoreMenu()
      expect(screen.queryByRole('button', { name: /abandon/i })).not.toBeInTheDocument()
      expect(screen.getByRole('button', { name: /delete/i })).toBeInTheDocument()
    })

    it('shows delete action on abandoned (also terminal)', () => {
      mockUseTaskState.data = makeTask({ status: 'abandoned' })
      render(withRouter(<TaskDetailPage />))
      openMoreMenu()
      expect(screen.getByRole('button', { name: /delete/i })).toBeInTheDocument()
    })
  })

  describe('abandon flow', () => {
    it('reveals inline confirm on first click', () => {
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      openMoreMenu()
      fireEvent.click(screen.getByRole('button', { name: /abandon/i }))
      expect(screen.getByText(/abandon this task\?/i)).toBeInTheDocument()
      expect(screen.getByRole('button', { name: /yes, abandon/i })).toBeInTheDocument()
    })

    it('calls useAbandonTask.mutateAsync on confirm', async () => {
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      openMoreMenu()
      fireEvent.click(screen.getByRole('button', { name: /abandon/i }))
      fireEvent.click(screen.getByRole('button', { name: /yes, abandon/i }))
      expect(mockAbandon.mutateAsync).toHaveBeenCalledWith({ task_id: 'task-1' })
      // Let the mutation settle inside act: the control resets its confirm
      // state once the promise resolves.
      await act(async () => {})
    })

    it('cancel returns to non-confirming state without calling mutate', () => {
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      openMoreMenu()
      fireEvent.click(screen.getByRole('button', { name: /abandon/i }))
      fireEvent.click(screen.getByRole('button', { name: /^cancel$/i }))
      expect(mockAbandon.mutateAsync).not.toHaveBeenCalled()
      expect(screen.getByRole('button', { name: /abandon/i })).toBeInTheDocument()
    })
  })

  describe('delete flow', () => {
    it('opens modal with type-to-confirm gate', () => {
      mockUseTaskState.data = makeTask({ status: 'archived' })
      render(withRouter(<TaskDetailPage />))
      openMoreMenu()
      fireEvent.click(screen.getByRole('button', { name: /^delete$/i }))
      expect(
        screen.getByRole('heading', { name: /delete this task forever/i }),
      ).toBeInTheDocument()
      const submit = screen.getByRole('button', { name: /delete forever/i })
      expect(submit).toBeDisabled()
    })

    it('enables submit only after typing "delete"', () => {
      mockUseTaskState.data = makeTask({ status: 'archived' })
      render(withRouter(<TaskDetailPage />))
      openMoreMenu()
      fireEvent.click(screen.getByRole('button', { name: /^delete$/i }))
      const input = screen.getByPlaceholderText('delete') as HTMLInputElement
      const submit = screen.getByRole('button', { name: /delete forever/i })

      fireEvent.change(input, { target: { value: 'wrong' } })
      expect(submit).toBeDisabled()

      fireEvent.change(input, { target: { value: 'delete' } })
      expect(submit).toBeEnabled()
    })

    it('calls useDeleteTask.mutateAsync on confirm and navigates to workspace hub', async () => {
      mockUseTaskState.data = makeTask({ status: 'archived' })
      render(withRouter(<TaskDetailPage />))
      openMoreMenu()
      fireEvent.click(screen.getByRole('button', { name: /^delete$/i }))
      const input = screen.getByPlaceholderText('delete') as HTMLInputElement
      fireEvent.change(input, { target: { value: 'delete' } })
      fireEvent.click(screen.getByRole('button', { name: /delete forever/i }))
      await Promise.resolve()
      await Promise.resolve()
      expect(mockDelete.mutateAsync).toHaveBeenCalledWith({ task_id: 'task-1' })
      expect(mockNavigate).toHaveBeenCalledWith('/workspace', { replace: true })
    })

    it('closes the open-tab entry on successful delete (no orphan tab)', async () => {
      useWorkspaceStore.getState().openTaskTab('task-other')
      mockUseTaskState.data = makeTask({ status: 'archived' })
      render(withRouter(<TaskDetailPage />))
      expect(useWorkspaceStore.getState().openTaskIds).toContain('task-1')
      openMoreMenu()
      fireEvent.click(screen.getByRole('button', { name: /^delete$/i }))
      const input = screen.getByPlaceholderText('delete') as HTMLInputElement
      fireEvent.change(input, { target: { value: 'delete' } })
      fireEvent.click(screen.getByRole('button', { name: /delete forever/i }))
      await Promise.resolve()
      await Promise.resolve()
      // Regression guard for the 2026-04-27 incident: deleting a task
      // left a stale entry in the workspace TileBar pointing at a 404.
      expect(useWorkspaceStore.getState().openTaskIds).not.toContain('task-1')
      expect(useWorkspaceStore.getState().openTaskIds).toContain('task-other')
      useWorkspaceStore.getState().closeTaskTab('task-other')
    })
  })

  describe('orphan-tab cleanup on 404', () => {
    it('drops the open-tab entry when useTask resolves to 404', () => {
      useWorkspaceStore.getState().openTaskTab('task-1')
      mockUseTaskState.data = undefined
      mockUseTaskState.isLoading = false
      mockUseTaskState.isError = true
      ;(mockUseTaskState as { error?: unknown }).error = {
        response: { status: 404 },
      }
      render(withRouter(<TaskDetailPage />))
      expect(useWorkspaceStore.getState().openTaskIds).not.toContain('task-1')
    })

    it('does NOT drop the tab on a transient 503', () => {
      useWorkspaceStore.getState().openTaskTab('task-1')
      mockUseTaskState.data = undefined
      mockUseTaskState.isLoading = false
      mockUseTaskState.isError = true
      ;(mockUseTaskState as { error?: unknown }).error = {
        response: { status: 503 },
      }
      render(withRouter(<TaskDetailPage />))
      // Network blip / circuit breaker open must not nuke the tab —
      // user reloads when the backend recovers and the tab is still
      // there.
      expect(useWorkspaceStore.getState().openTaskIds).toContain('task-1')
      useWorkspaceStore.getState().closeTaskTab('task-1')
    })
  })

  describe('vm + project lookup edge cases', () => {
    it('says why a project did not resolve instead of printing its id', () => {
      mockUseTaskState.data = makeTask({ project_id: 'p-deleted' })
      render(withRouter(<TaskDetailPage />))
      // A task is reachable by id across companies (ownership decides), so an
      // unresolved project means it is not in the ACTIVE company — not that it
      // is gone. Either way a UUID is not a name and must not be shown as one.
      expect(screen.queryByText('p-deleted')).not.toBeInTheDocument()
      expect(screen.getByText(/outside this company/i)).toBeInTheDocument()
    })

    it('renders vm-deleted label when task.vm_id is empty', () => {
      mockUseTaskState.data = makeTask({ vm_id: '' })
      render(withRouter(<TaskDetailPage />))
      expect(screen.getByText('VM deleted')).toBeInTheDocument()
    })
  })

  describe('backend label fallback', () => {
    it('renders the friendly label for known providers', () => {
      mockUseTaskState.data = makeTask({
        backend_config: { provider: 'codex' },
      })
      render(withRouter(<TaskDetailPage />))
      expect(screen.getByText('Codex')).toBeInTheDocument()
    })

    it('falls back to raw string for unknown future providers', () => {
      mockUseTaskState.data = makeTask({
        backend_config: { provider: 'experimental.runner' as never },
      })
      render(withRouter(<TaskDetailPage />))
      // Renders the raw string so unknown runners stay legible.
      expect(screen.getByText('experimental.runner')).toBeInTheDocument()
    })

    it('falls back to claude.code when provider is missing', () => {
      mockUseTaskState.data = makeTask({ backend_config: {} })
      render(withRouter(<TaskDetailPage />))
      expect(screen.getByText('Claude Code')).toBeInTheDocument()
    })
  })

  describe('mode toggle', () => {
    it('starts in chat mode by default', () => {
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      expect(screen.getByTestId('task-detail-page')).toHaveAttribute(
        'data-mode',
        'chat',
      )
      // Active tab carries data-state="active".
      expect(screen.getByTestId('work-mode-tab-chat')).toHaveAttribute(
        'data-state',
        'active',
      )
    })

    it('switches to files mode and persists in store', () => {
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      fireEvent.click(screen.getByTestId('work-mode-tab-files'))
      expect(screen.getByTestId('task-detail-page')).toHaveAttribute(
        'data-mode',
        'files',
      )
      expect(useWorkspaceStore.getState().getTaskMode('task-1')).toBe('files')
    })

    it('keeps both modes mounted (display-none switch) so chat state persists', () => {
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      // Chat slot is mounted whether visible or not.
      expect(screen.getByTestId('chat-mode-slot')).toBeInTheDocument()
      expect(screen.getByTestId('files-mode-slot')).toBeInTheDocument()
      fireEvent.click(screen.getByTestId('work-mode-tab-files'))
      // Both slots still in DOM after the switch — only the visibility class flips.
      expect(screen.getByTestId('chat-mode-slot')).toBeInTheDocument()
      expect(screen.getByTestId('files-mode-slot')).toBeInTheDocument()
    })
  })

  describe('task info disclosure', () => {
    it('starts collapsed by default', () => {
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      expect(screen.getByTestId('task-info-row')).toHaveAttribute(
        'data-state',
        'collapsed',
      )
      expect(screen.queryByTestId('task-info-body')).not.toBeInTheDocument()
    })

    it('expands when toggle clicked', () => {
      mockUseTaskState.data = makeTask({ status: 'active', stand_path: '/tmp/x' })
      render(withRouter(<TaskDetailPage />))
      expandTaskInfo()
      expect(screen.getByTestId('task-info-row')).toHaveAttribute(
        'data-state',
        'open',
      )
      expect(screen.getByTestId('task-info-body')).toBeInTheDocument()
      // Stand path block is mounted in the expanded body.
      expect(screen.getByText('/tmp/x')).toBeInTheDocument()
    })

    it('persists open state in workspace store', () => {
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      expandTaskInfo()
      expect(useWorkspaceStore.getState().getTaskInfoOpen('task-1')).toBe(true)
    })
  })

  describe('focus mode', () => {
    it('focus button is visible in chat mode', () => {
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      expect(screen.getByTestId('work-mode-focus-btn')).toBeInTheDocument()
    })

    it('focus button is hidden in files mode (no point focussing without a chat)', () => {
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      fireEvent.click(screen.getByTestId('work-mode-tab-files'))
      expect(screen.queryByTestId('work-mode-focus-btn')).not.toBeInTheDocument()
    })

    it('clicking focus replaces the chrome with the FocusModeShell', () => {
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      fireEvent.click(screen.getByTestId('work-mode-focus-btn'))
      // FocusModeShell mounts; the regular header strip and mode tabs unmount.
      expect(screen.getByTestId('focus-mode-shell')).toBeInTheDocument()
      expect(screen.queryByTestId('task-header-strip')).not.toBeInTheDocument()
      expect(screen.queryByTestId('work-mode-tabs')).not.toBeInTheDocument()
      expect(screen.getByTestId('task-detail-page')).toHaveAttribute(
        'data-focus',
        'on',
      )
    })

    it('exit button leaves focus mode', () => {
      mockUseTaskState.data = makeTask({ status: 'active' })
      render(withRouter(<TaskDetailPage />))
      fireEvent.click(screen.getByTestId('work-mode-focus-btn'))
      fireEvent.click(screen.getByTestId('focus-mode-exit-btn'))
      expect(screen.queryByTestId('focus-mode-shell')).not.toBeInTheDocument()
      expect(screen.getByTestId('task-header-strip')).toBeInTheDocument()
    })
  })

  describe('task name', () => {
    it('renders "Untitled task" placeholder when name is null', () => {
      mockUseTaskState.data = makeTask({ name: null })
      render(withRouter(<TaskDetailPage />))
      const h1 = screen.getByTestId('task-h1')
      expect(h1).toHaveAttribute('data-state', 'unnamed')
      expect(h1).toHaveTextContent('Untitled task')
    })

    it('renders the name as H1 when set', () => {
      mockUseTaskState.data = makeTask({ name: 'Add OAuth login' })
      render(withRouter(<TaskDetailPage />))
      const h1 = screen.getByTestId('task-h1')
      expect(h1).toHaveAttribute('data-state', 'named')
      expect(h1).toHaveTextContent('Add OAuth login')
    })

    it('treats whitespace-only name as null (placeholder, no rename leak)', () => {
      mockUseTaskState.data = makeTask({ name: '   ' })
      render(withRouter(<TaskDetailPage />))
      expect(screen.getByTestId('task-h1')).toHaveAttribute(
        'data-state',
        'unnamed',
      )
    })

    it('exposes "set name" item in more menu when unnamed', () => {
      mockUseTaskState.data = makeTask({ name: null, status: 'active' })
      render(withRouter(<TaskDetailPage />))
      openMoreMenu()
      const item = screen.getByTestId('task-more-rename')
      expect(item).toHaveTextContent(/set name/i)
    })

    it('exposes "rename" item in more menu when named', () => {
      mockUseTaskState.data = makeTask({ name: 'Old name', status: 'active' })
      render(withRouter(<TaskDetailPage />))
      openMoreMenu()
      const item = screen.getByTestId('task-more-rename')
      expect(item).toHaveTextContent(/rename/i)
    })

    it('rename item is visible on terminal status too', () => {
      mockUseTaskState.data = makeTask({ name: 'Old', status: 'archived' })
      render(withRouter(<TaskDetailPage />))
      openMoreMenu()
      expect(screen.getByTestId('task-more-rename')).toBeInTheDocument()
      // delete also visible on terminal — coexists with rename
      expect(screen.getByTestId('task-more-delete')).toBeInTheDocument()
    })
  })
})


// ---------------------------------------------------------------------------
// Chat transport trouble reaches a screen (lost-message incident, 2026-08-17)
// ---------------------------------------------------------------------------


describe('TaskDetailPage — the chat transport reports itself', () => {
  it('renders the WS error, which used to be written and never read', () => {
    mockUseTaskState.data = makeTask({ status: 'active' })
    mockWs.error = 'Could not send the message. Try again.'
    render(withRouter(<TaskDetailPage />))
    const banner = screen.getByTestId('task-chat-notice-banner')
    expect(banner).toHaveTextContent('Could not send the message. Try again.')
  })

  it('shows that banner in focus mode too — where no other strip survives', () => {
    mockUseTaskState.data = makeTask({ status: 'active' })
    mockWs.error = 'The connection was reset before the message was confirmed.'
    render(withRouter(<TaskDetailPage />))
    fireEvent.click(screen.getByTestId('work-mode-focus-btn'))
    expect(screen.getByTestId('task-detail-page').dataset.focus).toBe('on')
    expect(screen.getByTestId('task-chat-notice-banner')).toBeInTheDocument()
  })

  it('has no banner when the transport is quiet', () => {
    mockUseTaskState.data = makeTask({ status: 'active' })
    render(withRouter(<TaskDetailPage />))
    expect(screen.queryByTestId('task-chat-notice-banner')).not.toBeInTheDocument()
  })

  it('keeps the composer usable while the socket is down', () => {
    // Delivery falls back to REST, so gating the composer on a React mirror of
    // the socket bought nothing — and the mirror's lag was the race that lost a
    // message: the button was live while the transport was already gone.
    mockUseTaskState.data = makeTask({ status: 'active' })
    mockWs.isConnected = false
    render(withRouter(<TaskDetailPage />))
    expect(screen.getByTestId('chat-input-textarea')).not.toBeDisabled()
    // The pill still tells the operator what the socket is doing.
    expect(screen.getByTestId('task-ws-status-reconnecting')).toBeInTheDocument()
  })

  it('still locks the composer when the connection is fatally lost', () => {
    mockUseTaskState.data = makeTask({ status: 'active' })
    mockWs.fatalError = { message: 'bad token', code: 'auth_failed' }
    render(withRouter(<TaskDetailPage />))
    expect(screen.getByTestId('chat-input-textarea')).toBeDisabled()
  })
})
