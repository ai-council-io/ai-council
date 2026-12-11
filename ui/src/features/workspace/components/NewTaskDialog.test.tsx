import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { AxiosError } from 'axios'
import { MemoryRouter } from 'react-router'
import { NewTaskDialog } from './NewTaskDialog'
import type { Project, DeveloperVM } from '@/types/api'

// T7.7 — exercise the per-task model dropdown added on top of the
// existing backend picker. Mocks the data hooks so the dialog renders
// at the "agent backend" step without going through the network or a
// QueryClient.

const mockUseProjects = vi.fn()
const mockUseVMs = vi.fn()
const mockUseCreateTask = vi.fn()
const mockUseSuggestBranchName = vi.fn()
const mockUseForgeBranches = vi.fn()
const mockUseForgeConnections = vi.fn()
const mockUseForgeConnectionHealth = vi.fn()
const mockNavigate = vi.fn()

vi.mock('@/features/dashboard/api/use-projects', () => ({
  useProjects: () => mockUseProjects(),
}))
vi.mock('@/features/settings/vms/api/use-vms', () => ({
  useVMs: () => mockUseVMs(),
}))
vi.mock('@/features/projects/api/use-forge-repos', () => ({
  useForgeBranches: () => mockUseForgeBranches(),
  useForgeConnectionHealth: () => mockUseForgeConnectionHealth(),
}))
vi.mock('@/features/settings/forges/api/use-forges', () => ({
  useForgeConnections: () => mockUseForgeConnections(),
}))

// M7 — a live GitLab connection is the default so the existing forge-project
// fixtures reach the VM/branch/backend steps. Forge-gate tests override these.
const LIVE_GITLAB_CONNECTION = {
  provider: 'gitlab',
  installation_id: '',
  repos_count: 1,
  scopes: ['api'],
  connected_at: 0,
}
function primeForgeReady() {
  mockUseForgeConnections.mockReturnValue({
    data: { connections: [LIVE_GITLAB_CONNECTION] },
    isLoading: false,
  })
  mockUseForgeConnectionHealth.mockReturnValue({
    data: { status: 'ok', provider: 'gitlab' },
    isLoading: false,
  })
}
vi.mock('../api/use-tasks', () => ({
  useCreateTask: () => mockUseCreateTask(),
  useSuggestBranchName: () => mockUseSuggestBranchName(),
}))
vi.mock('react-router', async () => {
  const actual = await vi.importActual<typeof import('react-router')>('react-router')
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  }
})
vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}))
// ADR-120: a task is started with `Code · Edit` on its project (tasks.py). Every project may by
// default, so the tests written before the grant keep exercising what they were written for.
let mockMayStartOn: (projectId: string) => boolean = () => true
vi.mock('@/features/projects/lib/use-can-manage-project', () => ({
  useCanOnProject: () => (project: { id: string } | undefined, feature: string, action: string) =>
    Boolean(project) && feature === 'code' && action === 'edit' && mockMayStartOn(project!.id),
}))

const FAKE_PROJECT: Project = {
  id: 'p-1',
  name: 'Demo project',
  language: 'python',
  status: 'completed',
  created_at: 0,
  updated_at: 0,
  provider: 'gitlab',
  canonical_url: 'https://gitlab.com/demo/repo',
  default_branch: 'main',
} as unknown as Project

const FAKE_VM: DeveloperVM = {
  id: 'vm-1',
  user_id: 'u-1',
  name: 'mini-mac',
  enrollment_status: 'online',
  first_connected_at: 0,
  last_seen_at: 0,
  // The gateway says whether the caller may put the VM to work (api_gateway.vm_access).
  may_manage: true,
  may_run_tasks: true,
} as unknown as DeveloperVM


/** Idle «suggest branch name» mutation state; tests override the fields
 *  they exercise (pending / error / success). */
function makeSuggestState(overrides: Record<string, unknown> = {}) {
  return {
    mutateAsync: vi.fn().mockResolvedValue({ branch_name: 'feature/stub' }),
    isPending: false,
    isSuccess: false,
    isError: false,
    error: null,
    status: 'idle',
    reset: vi.fn(),
    ...overrides,
  }
}

function setupDialog(overrides: { mutateAsync?: ReturnType<typeof vi.fn> } = {}) {
  const mutateAsync = overrides.mutateAsync ?? vi.fn().mockResolvedValue({
    task: { id: 't-1' },
  })
  mockUseProjects.mockReturnValue({
    data: { projects: [FAKE_PROJECT] },
    isLoading: false,
    isError: false,
  })
  mockUseVMs.mockReturnValue({
    data: { vms: [FAKE_VM] },
    isLoading: false,
    isError: false,
  })
  mockUseCreateTask.mockReturnValue({
    mutateAsync,
    isPending: false,
  })
  mockUseSuggestBranchName.mockReturnValue(makeSuggestState())
  // Default: no forge branches loaded → BaseBranchField falls back to the
  // free-text input. Individual tests override this to exercise the dropdown.
  mockUseForgeBranches.mockReturnValue({
    data: { branches: [] },
    isLoading: false,
  })
  primeForgeReady()
  return { mutateAsync }
}

beforeEach(() => {
  vi.clearAllMocks()
  mockMayStartOn = () => true
  // Every render mounts useForgeBranches (gitflow base picker); give it a
  // safe default so tests that don't call setupDialog still have a value.
  mockUseForgeBranches.mockReturnValue({
    data: { branches: [] },
    isLoading: false,
  })
  // Same for the «suggest branch name» mutation hook.
  mockUseSuggestBranchName.mockReturnValue(makeSuggestState())
  // Likewise the forge-connection hooks mount on every render; default to a
  // live GitLab connection so forge-project fixtures aren't gated. Forge-gate
  // tests below override these after render setup.
  primeForgeReady()
})

function renderDialog() {
  return render(
    <MemoryRouter>
      <NewTaskDialog open={true} onOpenChange={() => {}} />
    </MemoryRouter>,
  )
}

async function reachBackendStep() {
  // Step 01 — pick the project.
  fireEvent.click(await screen.findByText(FAKE_PROJECT.name))
  // Step 02 — pick the VM.
  fireEvent.click(await screen.findByText(FAKE_VM.name))
  // Step 03 — branch is auto-filled with the default; just wait for the
  // Step 04 select to appear.
  await screen.findByLabelText(/^model$/i)
}


describe('NewTaskDialog · model picker (T7.7)', () => {
  it('defaults to claude-code\'s headline model', async () => {
    setupDialog()
    renderDialog()
    await reachBackendStep()

    const select = screen.getByLabelText(/^model$/i) as HTMLSelectElement
    expect(select.value).toBe('opus')
  })

  it('lists Claude family models when claude-code is active', async () => {
    setupDialog()
    renderDialog()
    await reachBackendStep()

    const options = screen
      .getAllByRole('option')
      .map((o) => (o as HTMLOptionElement).value)
    expect(options).toEqual(['opus', 'sonnet', 'haiku'])
  })

  it('keeps backend/model + staged visible when new-branch is toggled (no name yet)', async () => {
    setupDialog()
    renderDialog()
    await reachBackendStep()
    // Toggle "create a new branch" ON but leave the new-branch name empty —
    // branchReady is false, yet the lower half of the dialog must NOT vanish
    // (only the SPIN UP button is gated on branch readiness).
    fireEvent.click(screen.getByTestId('new-task-create-branch-toggle'))
    expect(screen.getByLabelText(/^model$/i)).toBeInTheDocument()
    expect(screen.getByText(/^preview$/i)).toBeInTheDocument()
  })

  it('switching provider to codex resets model to codex default', async () => {
    setupDialog()
    renderDialog()
    await reachBackendStep()

    fireEvent.click(screen.getByText('Codex'))

    await waitFor(() => {
      const select = screen.getByLabelText(/^model$/i) as HTMLSelectElement
      expect(select.value).toBe('gpt-5')
    })
    const options = screen
      .getAllByRole('option')
      .map((o) => (o as HTMLOptionElement).value)
    expect(options).toEqual(['gpt-5', 'gpt-4o'])
  })

  it('switching provider to gemini resets model to gemini default', async () => {
    setupDialog()
    renderDialog()
    await reachBackendStep()

    fireEvent.click(screen.getByText('Gemini CLI'))

    await waitFor(() => {
      const select = screen.getByLabelText(/^model$/i) as HTMLSelectElement
      expect(select.value).toBe('gemini-2.5-pro')
    })
  })

  it('user can change model within a provider', async () => {
    setupDialog()
    renderDialog()
    await reachBackendStep()

    const select = screen.getByLabelText(/^model$/i)
    fireEvent.change(select, { target: { value: 'opus' } })

    expect((select as HTMLSelectElement).value).toBe('opus')
  })

  it('staged preview reflects the chosen model', async () => {
    setupDialog()
    renderDialog()
    await reachBackendStep()

    const select = screen.getByLabelText(/^model$/i)
    fireEvent.change(select, { target: { value: 'haiku' } })

    // Staged preview lives in a <pre> block — assert against the
    // element's textContent directly so nested-match doesn't ambiguate.
    // Dialog renders into a portal, so query from document.body.
    const pre = document.body.querySelector('pre')
    expect(pre).not.toBeNull()
    expect(pre?.textContent).toContain('model         = "haiku"')
  })

  it('submits backend_config.model along with provider', async () => {
    const { mutateAsync } = setupDialog()
    renderDialog()
    await reachBackendStep()

    fireEvent.click(screen.getByText('Codex'))

    // Wait for the model reset effect.
    await waitFor(() => {
      const select = screen.getByLabelText(/^model$/i) as HTMLSelectElement
      expect(select.value).toBe('gpt-5')
    })

    fireEvent.change(screen.getByLabelText(/^model$/i), {
      target: { value: 'gpt-4o' },
    })

    const submit = screen.getByRole('button', { name: /spin up|create|start/i })
    fireEvent.click(submit)

    await waitFor(() => {
      expect(mutateAsync).toHaveBeenCalledTimes(1)
    })
    const payload = mutateAsync.mock.calls[0][0]
    expect(payload.backend_config).toEqual({
      provider: 'codex',
      model: 'gpt-4o',
    })
  })

  it('sends no token_caps when every limit is left empty', async () => {
    const { mutateAsync } = setupDialog()
    renderDialog()
    await reachBackendStep()

    fireEvent.click(screen.getByRole('button', { name: /spin up|create|start/i }))
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1))
    const payload = mutateAsync.mock.calls[0][0]
    expect(payload.backend_config.token_caps).toBeUndefined()
    expect(payload.backend_config).not.toHaveProperty('budget_usd_cap')
  })

  it('sends a limit per kind typed, as whole tokens, and drops what cannot be one', async () => {
    const { mutateAsync } = setupDialog()
    renderDialog()
    await reachBackendStep()

    fireEvent.change(screen.getByLabelText(/^output$/i), { target: { value: '100000' } })
    fireEvent.change(screen.getByLabelText(/^cache read$/i), { target: { value: '2.5' } })
    fireEvent.click(screen.getByRole('button', { name: /spin up|create|start/i }))
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1))
    const payload = mutateAsync.mock.calls[0][0]
    expect(payload.backend_config.token_caps).toEqual({ output_tokens: 100000 })
  })

  it('names no price beside any model it offers', async () => {
    setupDialog()
    renderDialog()
    await reachBackendStep()
    for (const label of ['Claude Code', 'Codex', 'Gemini CLI']) {
      const tab = screen.queryByText(label)
      if (tab) fireEvent.click(tab)
      const select = (await screen.findByLabelText(/^model$/i)) as HTMLSelectElement
      for (const option of Array.from(select.options)) expect(option.textContent).not.toMatch(/\$|Mtok|cost/i)
    }
    expect(screen.queryByText(/per Mtok|costliest|cheapest/i)).not.toBeInTheDocument()
  })

  it('omits precommit when no override + tests off (T8.2.d.2.c)', async () => {
    const { mutateAsync } = setupDialog()
    renderDialog()
    await reachBackendStep()

    fireEvent.click(screen.getByRole('button', { name: /spin up|create|start/i }))
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1))
    const payload = mutateAsync.mock.calls[0][0]
    expect(payload.backend_config.precommit).toBeUndefined()
  })

  it('submits trimmed lint override into backend_config.precommit (T8.2.d.2.c)', async () => {
    const { mutateAsync } = setupDialog()
    renderDialog()
    await reachBackendStep()

    fireEvent.change(screen.getByLabelText(/^lint command$/i), {
      target: { value: '  npm run lint  ' },
    })
    fireEvent.click(screen.getByRole('button', { name: /spin up|create|start/i }))
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1))
    const payload = mutateAsync.mock.calls[0][0]
    expect(payload.backend_config.precommit).toEqual({ lint_command: 'npm run lint' })
  })

  it('run_tests toggle lands in precommit when enabled (T8.2.d.2.c)', async () => {
    const { mutateAsync } = setupDialog()
    renderDialog()
    await reachBackendStep()

    // Two switches exist now (create-new-branch + run-tests); target the
    // run-tests one by its testid.
    fireEvent.click(screen.getByTestId('new-task-run-tests-toggle'))
    fireEvent.click(screen.getByRole('button', { name: /spin up|create|start/i }))
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1))
    const payload = mutateAsync.mock.calls[0][0]
    expect(payload.backend_config.precommit).toEqual({ run_tests: true })
  })
})


describe('NewTaskDialog · create new branch (gitflow)', () => {
  // Reaches the branch step (project + vm picked) without requiring the
  // backend step, since toggling new-branch mode happens in step 03.
  async function reachBranchStep() {
    fireEvent.click(await screen.findByText(FAKE_PROJECT.name))
    fireEvent.click(await screen.findByText(FAKE_VM.name))
    await screen.findByTestId('new-task-create-branch-toggle')
  }

  it('off by default → submits branch only, no base_branch', async () => {
    const { mutateAsync } = setupDialog()
    renderDialog()
    await reachBranchStep()

    fireEvent.click(screen.getByRole('button', { name: /spin up|create|start/i }))
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1))
    const payload = mutateAsync.mock.calls[0][0]
    expect(payload.branch).toBe('main') // auto-filled default
    expect(payload.base_branch).toBeUndefined()
  })

  it('on → sends new name as branch + base_branch = the base', async () => {
    const { mutateAsync } = setupDialog()
    renderDialog()
    await reachBranchStep()

    fireEvent.click(screen.getByTestId('new-task-create-branch-toggle'))
    fireEvent.change(screen.getByTestId('new-task-new-branch-input'), {
      target: { value: 'feature/oauth' },
    })
    fireEvent.click(screen.getByRole('button', { name: /spin up|create|start/i }))

    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1))
    const payload = mutateAsync.mock.calls[0][0]
    expect(payload.branch).toBe('feature/oauth')
    expect(payload.base_branch).toBe('main') // the auto-filled base
  })

  it('blocks submit until the new branch name is valid', async () => {
    setupDialog()
    renderDialog()
    await reachBranchStep()

    fireEvent.click(screen.getByTestId('new-task-create-branch-toggle'))
    // No new name yet → submit disabled.
    const submit = screen.getByRole('button', {
      name: /spin up|create|start/i,
    }) as HTMLButtonElement
    expect(submit.disabled).toBe(true)

    // A name equal to the base is rejected (nothing to branch off).
    fireEvent.change(screen.getByTestId('new-task-new-branch-input'), {
      target: { value: 'main' },
    })
    expect(submit.disabled).toBe(true)

    // A distinct name unlocks it.
    fireEvent.change(screen.getByTestId('new-task-new-branch-input'), {
      target: { value: 'feature/x' },
    })
    expect(submit.disabled).toBe(false)
  })

  it('forge branches render as a base-branch dropdown', async () => {
    setupDialog()
    mockUseForgeBranches.mockReturnValue({
      data: {
        branches: [
          { name: 'main', head_sha: 'a', protected: true },
          { name: 'develop', head_sha: 'b', protected: false },
          { name: 'release/1.2', head_sha: 'c', protected: false },
        ],
      },
      isLoading: false,
    })
    renderDialog()
    await reachBranchStep()
    fireEvent.click(screen.getByTestId('new-task-create-branch-toggle'))

    // The base field is now a <select> carrying the remote branches.
    const options = screen
      .getAllByRole('option')
      .map((o) => (o as HTMLOptionElement).value)
    expect(options).toEqual(
      expect.arrayContaining(['main', 'develop', 'release/1.2']),
    )
  })

  it('shows a reconnect CTA when the forge token is expired (reauth)', async () => {
    setupDialog()
    // useForgeBranches surfaces the api-gateway 409 forge_reauth_required.
    const reauthErr = new AxiosError('Request failed with status code 409')
    reauthErr.response = {
      status: 409,
      statusText: 'Conflict',
      headers: {},
      config: {} as never,
      data: {
        detail: {
          error_code: 'forge_reauth_required',
          provider: 'gitlab',
          message: 'GitLab refresh token expired',
        },
      },
    }
    mockUseForgeBranches.mockReturnValue({
      data: undefined,
      isLoading: false,
      error: reauthErr,
    })
    renderDialog()
    await reachBranchStep()
    fireEvent.click(screen.getByTestId('new-task-create-branch-toggle'))

    // Reconnect link to the forges settings + free-text base still available.
    const link = await screen.findByRole('link', { name: /reconnect/i })
    expect(link).toHaveAttribute('href', '/settings/forges')
    // Free-text base input is still present so the operator isn't blocked.
    expect(screen.getByTestId('new-task-new-branch-input')).toBeInTheDocument()
  })

  it('staged preview shows the new branch + base when in new-branch mode', async () => {
    setupDialog()
    renderDialog()
    await reachBranchStep()

    fireEvent.click(screen.getByTestId('new-task-create-branch-toggle'))
    fireEvent.change(screen.getByTestId('new-task-new-branch-input'), {
      target: { value: 'feature/preview' },
    })

    const pre = document.body.querySelector('pre')
    expect(pre?.textContent).toContain('branch        = "feature/preview"')
    expect(pre?.textContent).toContain('base_branch   = "main"')
  })
})


describe('NewTaskDialog · suggest branch name', () => {
  // Same reach as the gitflow block: project + vm picked, branch step up.
  async function reachBranchStep() {
    fireEvent.click(await screen.findByText(FAKE_PROJECT.name))
    fireEvent.click(await screen.findByText(FAKE_VM.name))
    await screen.findByTestId('new-task-create-branch-toggle')
  }

  function typeTaskName(value: string) {
    fireEvent.change(screen.getByTestId('new-task-name-input'), {
      target: { value },
    })
  }

  it('button appears only when new-branch mode is on', async () => {
    setupDialog()
    renderDialog()
    await reachBranchStep()

    expect(screen.queryByTestId('new-task-suggest-branch')).toBeNull()
    fireEvent.click(screen.getByTestId('new-task-create-branch-toggle'))
    expect(screen.getByTestId('new-task-suggest-branch')).toBeInTheDocument()
  })

  it('disabled while the task name is empty', async () => {
    setupDialog()
    renderDialog()
    await reachBranchStep()
    fireEvent.click(screen.getByTestId('new-task-create-branch-toggle'))

    const button = screen.getByTestId('new-task-suggest-branch') as HTMLButtonElement
    expect(button.disabled).toBe(true)
    expect(button).toHaveAttribute('title', 'Type a task name first')
  })

  it('click sends the trimmed task title', async () => {
    setupDialog()
    renderDialog()
    await reachBranchStep()
    typeTaskName('  Add OAuth login  ')
    fireEvent.click(screen.getByTestId('new-task-create-branch-toggle'))

    const button = screen.getByTestId('new-task-suggest-branch') as HTMLButtonElement
    expect(button.disabled).toBe(false)
    fireEvent.click(button)

    const state = mockUseSuggestBranchName.mock.results.at(-1)!.value
    await waitFor(() =>
      expect(state.mutateAsync).toHaveBeenCalledWith({ task_title: 'Add OAuth login' }),
    )
  })

  it('success fills the input with the sanitized git ref', async () => {
    setupDialog()
    mockUseSuggestBranchName.mockReturnValue(
      makeSuggestState({
        mutateAsync: vi.fn().mockResolvedValue({ branch_name: 'Feature/Add OAuth Login!' }),
      }),
    )
    renderDialog()
    await reachBranchStep()
    typeTaskName('Add OAuth login')
    fireEvent.click(screen.getByTestId('new-task-create-branch-toggle'))

    fireEvent.click(screen.getByTestId('new-task-suggest-branch'))

    await waitFor(() => {
      const input = screen.getByTestId('new-task-new-branch-input') as HTMLInputElement
      expect(input.value).toBe('feature/add-oauth-login')
    })
  })

  it('pending state disables the button and shows generating', async () => {
    setupDialog()
    mockUseSuggestBranchName.mockReturnValue(
      makeSuggestState({ isPending: true, status: 'pending' }),
    )
    renderDialog()
    await reachBranchStep()
    typeTaskName('Add OAuth login')
    fireEvent.click(screen.getByTestId('new-task-create-branch-toggle'))

    const button = screen.getByTestId('new-task-suggest-branch') as HTMLButtonElement
    expect(button.disabled).toBe(true)
    expect(button.textContent).toContain('Generating')
    expect(screen.getByTestId('new-task-suggest-branch-status').textContent)
      .toContain('Generating')
  })

  it('error state surfaces the server detail verbatim in an alert', async () => {
    // The server's own sentence rides `detail` — axios's boilerplate
    // "Request failed with status code 503" must never be what the
    // operator reads (carry-the-cause convention).
    const err = new AxiosError('Request failed with status code 503')
    err.response = {
      status: 503,
      statusText: 'Service Unavailable',
      headers: {},
      config: {} as never,
      data: { detail: 'agent offline' },
    }
    setupDialog()
    mockUseSuggestBranchName.mockReturnValue(
      makeSuggestState({ isError: true, status: 'error', error: err }),
    )
    renderDialog()
    await reachBranchStep()
    fireEvent.click(screen.getByTestId('new-task-create-branch-toggle'))

    const alert = screen.getByRole('alert')
    expect(alert.textContent).toContain('agent offline')
    expect(alert.textContent).not.toContain('Request failed')
  })

  it('manual editing clears the stale suggest status', async () => {
    setupDialog()
    const reset = vi.fn()
    mockUseSuggestBranchName.mockReturnValue(
      makeSuggestState({ isSuccess: true, status: 'success', reset }),
    )
    renderDialog()
    await reachBranchStep()
    fireEvent.click(screen.getByTestId('new-task-create-branch-toggle'))

    // A draft-ready pill is up; typing over it resets the mutation state.
    expect(screen.getByTestId('new-task-suggest-branch-status').textContent)
      .toContain('Draft ready')
    fireEvent.change(screen.getByTestId('new-task-new-branch-input'), {
      target: { value: 'feature/hand-typed' },
    })
    expect(reset).toHaveBeenCalled()
  })

  it('a draft that sanitizes to nothing shows the cause, not «draft ready»', async () => {
    // The call SUCCEEDS but the answer carries no git-ref characters at all
    // (e.g. a non-latin or punctuation-only line — a real axis on proxied
    // models). The mutation reports success, so without the guard the dialog
    // would render the emerald pill + «regenerate» over an EMPTY input.
    setupDialog()
    mockUseSuggestBranchName.mockReturnValue(
      makeSuggestState({
        // Post-success mutation state — the pill renders, and the guard must
        // flip it from «draft ready» to the error surface.
        isSuccess: true,
        status: 'success',
        mutateAsync: vi.fn().mockResolvedValue({ branch_name: 'ветка' }),
      }),
    )
    renderDialog()
    await reachBranchStep()
    typeTaskName('Добавить OAuth-вход')
    fireEvent.click(screen.getByTestId('new-task-create-branch-toggle'))

    fireEvent.click(screen.getByTestId('new-task-suggest-branch'))

    // The unusable banner names the outcome next to the field …
    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toContain('Draft unusable')
    // … the pill reads error, NOT draft ready …
    await waitFor(() => {
      expect(screen.getByTestId('new-task-suggest-branch-status').textContent)
        .toContain('Error')
    })
    // … and nothing was written into the input.
    expect(
      (screen.getByTestId('new-task-new-branch-input') as HTMLInputElement).value,
    ).toBe('')
  })

  it('a retry after an unusable draft clears the banner when it succeeds', async () => {
    setupDialog()
    mockUseSuggestBranchName.mockReturnValue(
      makeSuggestState({
        mutateAsync: vi.fn()
          .mockResolvedValueOnce({ branch_name: '***' })
          .mockResolvedValueOnce({ branch_name: 'feature/second-try' }),
      }),
    )
    renderDialog()
    await reachBranchStep()
    typeTaskName('Add OAuth login')
    fireEvent.click(screen.getByTestId('new-task-create-branch-toggle'))

    // First attempt: the draft sanitizes to nothing → the unusable banner.
    fireEvent.click(screen.getByTestId('new-task-suggest-branch'))
    await screen.findByRole('alert')

    // Second attempt: the banner is dropped and a usable draft lands.
    fireEvent.click(screen.getByTestId('new-task-suggest-branch'))
    await waitFor(() => {
      expect(screen.queryByRole('alert')).toBeNull()
      expect(
        (screen.getByTestId('new-task-new-branch-input') as HTMLInputElement).value,
      ).toBe('feature/second-try')
    })
  })
})


describe('NewTaskDialog · branch step', () => {
  // Regression: typing the FIRST character into the branch input used
  // to flip ``stepBranch`` to 'done' and unmount the input mid-keystroke
  // — the user could not enter a custom branch at all. Now the input
  // stays mounted and editable.

  it('keeps the branch input editable while the user types', async () => {
    setupDialog()
    renderDialog()
    fireEvent.click(await screen.findByText(FAKE_PROJECT.name))
    fireEvent.click(await screen.findByText(FAKE_VM.name))

    // The auto-fill effect populates with default_branch ("main"). The
    // input must still be visible and editable.
    const input = await screen.findByPlaceholderText(/main/i) as HTMLInputElement
    expect(input).toBeInTheDocument()
    expect(input.value).toBe('main')

    // Clear and retype — the input must remain mounted across every
    // intermediate value.
    fireEvent.change(input, { target: { value: '' } })
    expect(screen.getByPlaceholderText(/main/i)).toBe(input)
    fireEvent.change(input, { target: { value: 'f' } })
    expect(screen.getByPlaceholderText(/main/i)).toBe(input)
    fireEvent.change(input, { target: { value: 'feature/x' } })
    expect((screen.getByPlaceholderText(/main/i) as HTMLInputElement).value)
      .toBe('feature/x')
  })

  it('auto-fills with `current_branch` when present (live HEAD)', async () => {
    // Local-provider project: api-gateway returns the real working-tree
    // HEAD. The dialog must prefer that over the seed-time
    // `default_branch` so the user starts on the branch they're on.
    mockUseProjects.mockReturnValue({
      data: {
        projects: [{
          ...FAKE_PROJECT,
          default_branch: 'main',
          current_branch: 'stable',
          provider: 'local',
        }],
      },
      isLoading: false,
      isError: false,
    })
    mockUseVMs.mockReturnValue({
      data: { vms: [FAKE_VM] },
      isLoading: false,
      isError: false,
    })
    mockUseCreateTask.mockReturnValue({
      mutateAsync: vi.fn(),
      isPending: false,
    })
    renderDialog()
    fireEvent.click(await screen.findByText(FAKE_PROJECT.name))
    fireEvent.click(await screen.findByText(FAKE_VM.name))

    // Auto-filled with `current_branch`, not `default_branch`.
    const input = await screen.findByDisplayValue('stable') as HTMLInputElement
    expect(input).toBeInTheDocument()
  })

  it('falls back to default_branch when current_branch is null', async () => {
    // Forge-backed project: api-gateway leaves current_branch null
    // because there's no local working tree to inspect.
    mockUseProjects.mockReturnValue({
      data: {
        projects: [{
          ...FAKE_PROJECT,
          default_branch: 'main',
          current_branch: null,
        }],
      },
      isLoading: false,
      isError: false,
    })
    mockUseVMs.mockReturnValue({
      data: { vms: [FAKE_VM] },
      isLoading: false,
      isError: false,
    })
    mockUseCreateTask.mockReturnValue({
      mutateAsync: vi.fn(),
      isPending: false,
    })
    renderDialog()
    fireEvent.click(await screen.findByText(FAKE_PROJECT.name))
    fireEvent.click(await screen.findByText(FAKE_VM.name))

    const input = await screen.findByDisplayValue('main') as HTMLInputElement
    expect(input).toBeInTheDocument()
  })
})

describe('NewTaskDialog · VM picker filtering', () => {
  // Revoked VMs are dead and can never come back online, so the new-task
  // picker must hide them — offering them would be meaningless. The Settings
  // page still lists them (for purge); only the picker filters.

  function selectProject() {
    return fireEvent.click(screen.getByText(FAKE_PROJECT.name))
  }

  it('hides revoked VMs from the picker but keeps live ones', async () => {
    const revoked = {
      ...FAKE_VM,
      id: 'vm-revoked',
      name: 'dead-box',
      enrollment_status: 'revoked',
    } as unknown as DeveloperVM
    mockUseProjects.mockReturnValue({
      data: { projects: [FAKE_PROJECT] },
      isLoading: false,
      isError: false,
    })
    mockUseVMs.mockReturnValue({
      data: { vms: [FAKE_VM, revoked] },
      isLoading: false,
      isError: false,
    })
    mockUseCreateTask.mockReturnValue({ mutateAsync: vi.fn(), isPending: false })
    renderDialog()
    await screen.findByText(FAKE_PROJECT.name)
    selectProject()

    // The online VM is offered…
    expect(await screen.findByText(FAKE_VM.name)).toBeInTheDocument()
    // …the revoked one is not.
    expect(screen.queryByText('dead-box')).not.toBeInTheDocument()
  })

  // ADR-120: `Developer VMs · View` lists the company's whole fleet; none of those machines is
  // the caller's to run an agent on, and the server refuses a task on one (403).
  it('offers only the VMs the caller may put to work', async () => {
    const seenOnly = {
      ...FAKE_VM,
      id: 'vm-seen',
      name: 'colleague-box',
      may_manage: false,
      may_run_tasks: false,
    } as unknown as DeveloperVM
    mockUseProjects.mockReturnValue({
      data: { projects: [FAKE_PROJECT] },
      isLoading: false,
      isError: false,
    })
    mockUseVMs.mockReturnValue({
      data: { vms: [FAKE_VM, seenOnly] },
      isLoading: false,
      isError: false,
    })
    mockUseCreateTask.mockReturnValue({ mutateAsync: vi.fn(), isPending: false })
    renderDialog()
    await screen.findByText(FAKE_PROJECT.name)
    selectProject()

    expect(await screen.findByText(FAKE_VM.name)).toBeInTheDocument()
    expect(screen.queryByText('colleague-box')).not.toBeInTheDocument()
  })

  // RN-D21: a machine open to the caller's company runs their task, though they manage nothing
  // on it — the local agent is open to the default company right after install.
  it('offers a machine open to the caller’s company', async () => {
    const openToCompany = {
      ...FAKE_VM,
      id: 'vm-shared',
      name: 'council server',
      may_manage: false,
      may_run_tasks: true,
    } as unknown as DeveloperVM
    mockUseProjects.mockReturnValue({
      data: { projects: [FAKE_PROJECT] },
      isLoading: false,
      isError: false,
    })
    mockUseVMs.mockReturnValue({
      data: { vms: [openToCompany] },
      isLoading: false,
      isError: false,
    })
    mockUseCreateTask.mockReturnValue({ mutateAsync: vi.fn(), isPending: false })
    renderDialog()
    await screen.findByText(FAKE_PROJECT.name)
    selectProject()

    expect(await screen.findByText('council server')).toBeInTheDocument()
  })

  it('treats a fleet the caller may only read as having no VM to run on', async () => {
    const seenOnly = {
      ...FAKE_VM,
      id: 'vm-seen',
      name: 'colleague-box',
      may_manage: false,
      may_run_tasks: false,
    } as unknown as DeveloperVM
    mockUseProjects.mockReturnValue({
      data: { projects: [FAKE_PROJECT] },
      isLoading: false,
      isError: false,
    })
    mockUseVMs.mockReturnValue({
      data: { vms: [seenOnly] },
      isLoading: false,
      isError: false,
    })
    mockUseCreateTask.mockReturnValue({ mutateAsync: vi.fn(), isPending: false })
    renderDialog()
    await screen.findByText(FAKE_PROJECT.name)
    selectProject()

    expect(await screen.findByText(/enrol a developer vm/i)).toBeInTheDocument()
    expect(screen.queryByText('colleague-box')).not.toBeInTheDocument()
  })

  it('shows the "enrol a VM" empty state when only revoked VMs exist', async () => {
    const revoked = {
      ...FAKE_VM,
      id: 'vm-revoked',
      name: 'dead-box',
      enrollment_status: 'revoked',
    } as unknown as DeveloperVM
    mockUseProjects.mockReturnValue({
      data: { projects: [FAKE_PROJECT] },
      isLoading: false,
      isError: false,
    })
    mockUseVMs.mockReturnValue({
      data: { vms: [revoked] },
      isLoading: false,
      isError: false,
    })
    mockUseCreateTask.mockReturnValue({ mutateAsync: vi.fn(), isPending: false })
    renderDialog()
    await screen.findByText(FAKE_PROJECT.name)
    selectProject()

    // A list of only-revoked VMs is equivalent to having no usable VM at all,
    // so the operator is told to enrol one rather than "boot an offline VM".
    expect(await screen.findByText(/enrol a developer vm/i)).toBeInTheDocument()
  })
})


describe('NewTaskDialog · forge-readiness gate (M7)', () => {
  // Deploy in the VM clones/commits/pushes under the DOER's OWN forge identity.
  // A forge project the doer has no live connection to must be blocked up front,
  // before the (deep-in-the-VM) clone can fail. Local projects never gate.

  const submit = () =>
    screen.getByRole('button', { name: /spin up|create|start/i }) as HTMLButtonElement

  it('gates a forge project when the doer has NO connection', async () => {
    setupDialog()
    // No connection row for the project's provider.
    mockUseForgeConnections.mockReturnValue({
      data: { connections: [] },
      isLoading: false,
    })
    mockUseForgeConnectionHealth.mockReturnValue({ data: undefined, isLoading: false })
    renderDialog()
    fireEvent.click(await screen.findByText(FAKE_PROJECT.name))

    // The connect-your-forge EmptyState replaces the VM/branch/backend flow…
    expect(
      await screen.findByText(/connect your gitlab account/i),
    ).toBeInTheDocument()
    const link = screen.getByRole('link', { name: /connect a forge/i })
    expect(link).toHaveAttribute('href', '/settings/forges')
    // …and submit is disabled.
    expect(submit().disabled).toBe(true)
    // The VM picker never appears — the whole downstream flow is hidden.
    expect(screen.queryByText(FAKE_VM.name)).not.toBeInTheDocument()
  })

  it('does NOT gate a forge project with a live connection', async () => {
    setupDialog() // primeForgeReady → live GitLab connection + status ok
    renderDialog()
    await reachBackendStep()

    // No gate, and submit is allowed once the standard preconditions are met.
    expect(screen.queryByText(/connect your gitlab account/i)).not.toBeInTheDocument()
    expect(submit().disabled).toBe(false)
  })

  it('gates a forge project whose connection is reauth_required (dead token)', async () => {
    setupDialog()
    // A row exists, but the token is dead → treat as not-ready.
    mockUseForgeConnectionHealth.mockReturnValue({
      data: { status: 'reauth_required', provider: 'gitlab' },
      isLoading: false,
    })
    renderDialog()
    fireEvent.click(await screen.findByText(FAKE_PROJECT.name))

    expect(
      await screen.findByText(/connect your gitlab account/i),
    ).toBeInTheDocument()
    expect(submit().disabled).toBe(true)
  })

  it('never gates a LOCAL project by forge, even with no connection', async () => {
    setupDialog()
    mockUseProjects.mockReturnValue({
      data: {
        projects: [{ ...FAKE_PROJECT, provider: 'local', current_branch: 'main' }],
      },
      isLoading: false,
      isError: false,
    })
    // Absent + dead forge state must not matter for a local project.
    mockUseForgeConnections.mockReturnValue({
      data: { connections: [] },
      isLoading: false,
    })
    mockUseForgeConnectionHealth.mockReturnValue({
      data: { status: 'reauth_required', provider: 'gitlab' },
      isLoading: false,
    })
    renderDialog()
    fireEvent.click(await screen.findByText(FAKE_PROJECT.name))
    fireEvent.click(await screen.findByText(FAKE_VM.name))
    // Reaches the backend step → the flow was never gated.
    await screen.findByLabelText(/^model$/i)
    expect(screen.queryByText(/connect your gitlab account/i)).not.toBeInTheDocument()
    expect(submit().disabled).toBe(false)
  })
})


describe('NewTaskDialog · Code · Edit (ADR-120)', () => {
  const OTHER = { ...FAKE_PROJECT, id: 'p-2', name: 'Someone elses project' } as unknown as Project

  it('lists a project the caller may not start a task on, but will not pick it, and says why', async () => {
    setupDialog()
    mockUseProjects.mockReturnValue({ data: { projects: [FAKE_PROJECT, OTHER] }, isLoading: false, isError: false })
    mockMayStartOn = (id) => id !== 'p-2'
    renderDialog()
    const row = (await screen.findByText('Someone elses project')).closest('button') as HTMLButtonElement
    expect(row).toBeDisabled()
    expect(row).toHaveTextContent('Code · Edit')
    // Control: the project the caller may work on is still pickable.
    expect((screen.getByText(FAKE_PROJECT.name).closest('button') as HTMLButtonElement).disabled).toBe(false)
  })

  it('does not preselect a project the caller may not start a task on', async () => {
    setupDialog()
    mockMayStartOn = () => false
    render(
      <MemoryRouter>
        <NewTaskDialog open={true} onOpenChange={() => {}} initialProjectId="p-1" />
      </MemoryRouter>,
    )
    await screen.findByText(FAKE_PROJECT.name)
    // Nothing picked: the VM step, which follows a chosen project, never opens.
    expect(screen.queryByText(FAKE_VM.name)).toBeNull()
  })
})

// RF-5.1 — the behaviour the split into hooks and step components must keep. Each test is green on
// the dialog as it stood before the split (knowledge/note/1d657d0d26bd42318c72afd80dbf54ec).
describe('NewTaskDialog · behaviour held across the split (RF-5.1)', () => {
  const LOCAL: Project = {
    ...FAKE_PROJECT, id: 'p-local', name: 'Local repo', provider: 'local',
    default_branch: 'main', current_branch: 'stable',
  } as unknown as Project

  function serverRefusal(detail: string) {
    const err = new AxiosError('Request failed with status code 409')
    err.response = {
      status: 409, statusText: 'Conflict', headers: {}, config: {} as never, data: { detail },
    }
    return err
  }

  function submitButton() {
    return screen.getByRole('button', { name: /start task|starting/i }) as HTMLButtonElement
  }

  it('a server refusal keeps every typed field, names the cause and leaves the dialog open', async () => {
    const { mutateAsync } = setupDialog({
      mutateAsync: vi.fn().mockRejectedValue(serverRefusal('branch is locked by another task')),
    })
    const onOpenChange = vi.fn()
    render(
      <MemoryRouter>
        <NewTaskDialog open={true} onOpenChange={onOpenChange} />
      </MemoryRouter>,
    )
    fireEvent.change(screen.getByTestId('new-task-name-input'), { target: { value: 'Add OAuth' } })
    fireEvent.click(await screen.findByText(FAKE_PROJECT.name))
    fireEvent.click(await screen.findByText(FAKE_VM.name))
    fireEvent.click(await screen.findByTestId('new-task-create-branch-toggle'))
    fireEvent.change(screen.getByTestId('new-task-new-branch-input'), { target: { value: 'feature/oauth' } })
    fireEvent.change(screen.getByLabelText('Lint command'), { target: { value: 'ruff check' } })
    fireEvent.change(screen.getByLabelText('Test command'), { target: { value: 'pytest -q' } })

    fireEvent.click(submitButton())
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1))

    const alert = await screen.findByText('branch is locked by another task')
    expect(alert.closest('[role="alert"]')).not.toBeNull()
    expect(onOpenChange).not.toHaveBeenCalled()
    expect(mockNavigate).not.toHaveBeenCalled()
    expect((screen.getByTestId('new-task-name-input') as HTMLInputElement).value).toBe('Add OAuth')
    expect((screen.getByTestId('new-task-new-branch-input') as HTMLInputElement).value).toBe('feature/oauth')
    expect((screen.getByLabelText('Branch') as HTMLInputElement).value).toBe('main')
    expect((screen.getByLabelText('Lint command') as HTMLInputElement).value).toBe('ruff check')
    expect((screen.getByLabelText('Test command') as HTMLInputElement).value).toBe('pytest -q')
    expect(submitButton().disabled).toBe(false)
  })

  it('a success closes the dialog, names what started and opens the task', async () => {
    const { toast } = await import('sonner')
    const { mutateAsync } = setupDialog()
    const onOpenChange = vi.fn()
    render(
      <MemoryRouter>
        <NewTaskDialog open={true} onOpenChange={onOpenChange} />
      </MemoryRouter>,
    )
    fireEvent.click(await screen.findByText(FAKE_PROJECT.name))
    fireEvent.click(await screen.findByText(FAKE_VM.name))
    fireEvent.click(await screen.findByTestId('new-task-create-branch-toggle'))
    fireEvent.change(screen.getByTestId('new-task-new-branch-input'), { target: { value: 'feature/oauth' } })
    fireEvent.click(submitButton())

    await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith('/workspace/tasks/t-1'))
    expect(mutateAsync).toHaveBeenCalledTimes(1)
    expect(onOpenChange).toHaveBeenCalledWith(false)
    expect(toast.success).toHaveBeenCalledWith('Task started on mini-mac', {
      description: expect.stringMatching(/^claude-code · .+ · feature\/oauth \(from main\)$/),
    })
  })

  it('the payload carries the name only when one was typed, trimmed', async () => {
    const { mutateAsync } = setupDialog()
    renderDialog()
    fireEvent.change(screen.getByTestId('new-task-name-input'), { target: { value: '  Add OAuth  ' } })
    await reachBackendStep()
    fireEvent.click(submitButton())
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1))
    expect(mutateAsync.mock.calls[0][0].name).toBe('Add OAuth')
    expect(mutateAsync.mock.calls[0][0].project_id).toBe('p-1')
    expect(mutateAsync.mock.calls[0][0].vm_id).toBe('vm-1')
  })

  it('reopening the dialog resets every field and the suggest state', async () => {
    setupDialog()
    const reset = vi.fn()
    mockUseSuggestBranchName.mockReturnValue(makeSuggestState({ reset }))
    const view = render(
      <MemoryRouter>
        <NewTaskDialog open={true} onOpenChange={() => {}} />
      </MemoryRouter>,
    )
    fireEvent.change(screen.getByTestId('new-task-name-input'), { target: { value: 'Add OAuth' } })
    fireEvent.click(await screen.findByText(FAKE_PROJECT.name))
    fireEvent.click(await screen.findByText(FAKE_VM.name))
    await screen.findByLabelText('Branch')
    reset.mockClear()

    view.rerender(
      <MemoryRouter>
        <NewTaskDialog open={false} onOpenChange={() => {}} />
      </MemoryRouter>,
    )
    view.rerender(
      <MemoryRouter>
        <NewTaskDialog open={true} onOpenChange={() => {}} />
      </MemoryRouter>,
    )

    expect(reset).toHaveBeenCalled()
    expect((screen.getByTestId('new-task-name-input') as HTMLInputElement).value).toBe('')
    // Back at step 1: the project list is open and no VM step follows it.
    expect(screen.getByLabelText('Search projects')).toBeInTheDocument()
    expect(screen.queryByLabelText('Branch')).toBeNull()
  })

  it('an initial project that loads after the dialog opened is picked then, never over a manual pick', async () => {
    setupDialog()
    mockUseProjects.mockReturnValue({ data: undefined, isLoading: true, isError: false })
    const view = render(
      <MemoryRouter>
        <NewTaskDialog open={true} onOpenChange={() => {}} initialProjectId="p-1" />
      </MemoryRouter>,
    )
    expect(screen.queryByText(FAKE_VM.name)).toBeNull()

    mockUseProjects.mockReturnValue({ data: { projects: [FAKE_PROJECT] }, isLoading: false, isError: false })
    view.rerender(
      <MemoryRouter>
        <NewTaskDialog open={true} onOpenChange={() => {}} initialProjectId="p-1" />
      </MemoryRouter>,
    )
    // Picked late: the VM step that follows a chosen project is open.
    expect(await screen.findByText(FAKE_VM.name)).toBeInTheDocument()
  })

  it('a late project list does not replace a project the person picked by hand', async () => {
    setupDialog()
    mockUseProjects.mockReturnValue({ data: { projects: [LOCAL] }, isLoading: false, isError: false })
    const view = render(
      <MemoryRouter>
        <NewTaskDialog open={true} onOpenChange={() => {}} initialProjectId="p-1" />
      </MemoryRouter>,
    )
    fireEvent.click(await screen.findByText(LOCAL.name))

    mockUseProjects.mockReturnValue({
      data: { projects: [LOCAL, FAKE_PROJECT] }, isLoading: false, isError: false,
    })
    view.rerender(
      <MemoryRouter>
        <NewTaskDialog open={true} onOpenChange={() => {}} initialProjectId="p-1" />
      </MemoryRouter>,
    )
    expect(screen.getByText(LOCAL.name)).toBeInTheDocument()
    expect(screen.queryByText(FAKE_PROJECT.name)).toBeNull()
  })

  it('changing the project drops the VM and fills the new project’s own branch', async () => {
    setupDialog()
    mockUseProjects.mockReturnValue({
      data: { projects: [FAKE_PROJECT, LOCAL] }, isLoading: false, isError: false,
    })
    renderDialog()
    fireEvent.click(await screen.findByText(FAKE_PROJECT.name))
    fireEvent.click(await screen.findByText(FAKE_VM.name))
    const branch = (await screen.findByLabelText('Branch')) as HTMLInputElement
    expect(branch.value).toBe('main')
    fireEvent.change(branch, { target: { value: 'feature/x' } })

    // The project header's «Change» comes first; the VM's second.
    fireEvent.click(screen.getAllByRole('button', { name: /change/i })[0]!)
    fireEvent.click(await screen.findByText(LOCAL.name))

    // The VM was dropped: the picker is back, and there is no branch step before a VM.
    expect(screen.queryByLabelText('Branch')).toBeNull()
    fireEvent.click(await screen.findByText(FAKE_VM.name))
    expect(((await screen.findByLabelText('Branch')) as HTMLInputElement).value).toBe('stable')
  })

  it('a local project whose HEAD could not be read leaves the branch empty, never default_branch', async () => {
    setupDialog()
    mockUseProjects.mockReturnValue({
      data: { projects: [{ ...LOCAL, current_branch: null }] }, isLoading: false, isError: false,
    })
    renderDialog()
    fireEvent.click(await screen.findByText(LOCAL.name))
    fireEvent.click(await screen.findByText(FAKE_VM.name))

    expect(((await screen.findByLabelText('Branch')) as HTMLInputElement).value).toBe('')
    expect(screen.getByText(/Could not detect the checked-out branch/)).toBeInTheDocument()
    expect(submitButton().disabled).toBe(true)
  })

  it('forge branches snap a base missing from the list to the default branch', async () => {
    setupDialog()
    mockUseProjects.mockReturnValue({
      data: { projects: [{ ...FAKE_PROJECT, current_branch: 'feature/gone' }] },
      isLoading: false, isError: false,
    })
    mockUseForgeBranches.mockReturnValue({
      data: { branches: [{ name: 'develop', protected: false }, { name: 'main', protected: true }] },
      isLoading: false,
    })
    renderDialog()
    fireEvent.click(await screen.findByText(FAKE_PROJECT.name))
    fireEvent.click(await screen.findByText(FAKE_VM.name))
    fireEvent.click(await screen.findByTestId('new-task-create-branch-toggle'))

    await waitFor(() =>
      expect((screen.getByLabelText('Base branch') as HTMLSelectElement).value).toBe('main'))
  })

  it('forge branches snap to the first one when the default branch is not listed either', async () => {
    setupDialog()
    mockUseProjects.mockReturnValue({
      data: { projects: [{ ...FAKE_PROJECT, default_branch: 'trunk', current_branch: 'feature/gone' }] },
      isLoading: false, isError: false,
    })
    mockUseForgeBranches.mockReturnValue({
      data: { branches: [{ name: 'develop', protected: false }, { name: 'main', protected: true }] },
      isLoading: false,
    })
    renderDialog()
    fireEvent.click(await screen.findByText(FAKE_PROJECT.name))
    fireEvent.click(await screen.findByText(FAKE_VM.name))
    fireEvent.click(await screen.findByTestId('new-task-create-branch-toggle'))

    await waitFor(() =>
      expect((screen.getByLabelText('Base branch') as HTMLSelectElement).value).toBe('develop'))
  })

  it('picking the backend already chosen keeps the model picked within it', async () => {
    setupDialog()
    renderDialog()
    await reachBackendStep()
    const select = screen.getByLabelText(/^model$/i) as HTMLSelectElement
    const other = Array.from(select.options).map((o) => o.value).find((v) => v !== select.value)!
    fireEvent.change(select, { target: { value: other } })
    fireEvent.click(screen.getByRole('button', { name: /claude code/i }))
    expect((screen.getByLabelText(/^model$/i) as HTMLSelectElement).value).toBe(other)
  })

  it('while the forge connections load the forge gate stays open', async () => {
    setupDialog()
    mockUseForgeConnections.mockReturnValue({ data: undefined, isLoading: true })
    renderDialog()
    fireEvent.click(await screen.findByText(FAKE_PROJECT.name))
    expect(await screen.findByText(FAKE_VM.name)).toBeInTheDocument()
    expect(screen.queryByText('Forge not connected')).toBeNull()
  })
})
