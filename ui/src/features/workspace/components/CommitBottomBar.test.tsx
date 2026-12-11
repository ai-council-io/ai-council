import { beforeEach, describe, expect, it, vi } from 'vitest'
import { extractApiError } from '@/lib/api-errors'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import { CommitBottomBar } from './CommitBottomBar'


// T8.2.c + T8.2.d.1.d — exercise the workspace commit bottom bar's
// states (idle, generating, draft-ready, edited, committing, committed,
// error) plus the collapse/expand affordance and the wired Commit
// button. Both mutation hooks are stubbed so tests don't reach for
// QueryClient or the network — drives one rendering shape per state.

const mockUseSuggest = vi.fn()
const mockUseCommit = vi.fn()
const mockUsePush = vi.fn()
const mockUseCreateMr = vi.fn()
const mockUsePrecheck = vi.fn()

vi.mock('@/features/workspace/api/use-run-precommit-check', () => ({
  useRunPreCommitCheck: () => mockUsePrecheck(),
}))

// Pre-merge quality (T11.6.followup-a) reads the cached analysis via useQuery;
// stub it quiescent (no cached report) so these tests need no QueryClient.
vi.mock('@/features/workspace/api/use-task-analysis', () => ({
  useTaskAnalysisReport: () => ({ data: null }),
}))

vi.mock('@/features/workspace/api/use-tasks', () => ({
  useSuggestCommitMessage: () => mockUseSuggest(),
  useCommitTask: () => mockUseCommit(),
  useTaskPush: () => mockUsePush(),
  useCreateMRTask: () => mockUseCreateMr(),
  // The error class is referenced via `instanceof` in CommitBottomBar
  // — re-export the real class so the test path's thrown errors
  // discriminate correctly.  No mock for the class itself.
  PushPolicyViolationError: class PushPolicyViolationError extends Error {
    detail: { type: string; reasons: string[]; message: string }
    constructor(detail: { type: string; reasons: string[]; message: string }) {
      super(detail.message)
      this.name = 'PushPolicyViolationError'
      this.detail = detail
    }
  },
  // T-WD-011 — sibling error class for the critical-smell gate.
  SmellDeltaViolationError: class SmellDeltaViolationError extends Error {
    detail: {
      type: string
      violations: { smell_type: string; severity: string; description: string; file_path: string; entity_fqn: string }[]
      message: string
    }
    constructor(detail: {
      type: string
      violations: { smell_type: string; severity: string; description: string; file_path: string; entity_fqn: string }[]
      message: string
    }) {
      super(detail.message)
      this.name = 'SmellDeltaViolationError'
      this.detail = detail
    }
  },
}))

// useAuth mock — kept available for any modal that needs role context
// (none currently, since the must-convention gate switched from
// admin-override to ack-checkboxes 2026-05-03).  Tests that need
// admin role can still flip the mock per their own scenario.
const mockUseAuth = vi.fn()
vi.mock('@/features/auth/hooks/use-auth', () => ({
  useAuth: () => mockUseAuth(),
}))

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}))

// ADR-120: push and MR answer to `Code · Edit` on the task's project (tasks.py
// `_may_change_code`). Granted by default; the permission tests flip it.
let mockMayChangeCode = true
vi.mock('@/features/projects/api/use-project', () => ({
  useProject: () => ({ data: undefined, isLoading: false }),
}))
vi.mock('@/features/projects/lib/use-can-manage-project', () => ({
  useCanOnProject: () => (_p: unknown, feature: string, action: string) =>
    feature === 'code' && action === 'edit' ? mockMayChangeCode : false,
}))


type SuggestState = {
  mutate: ReturnType<typeof vi.fn>
  isPending: boolean
  isError: boolean
  isSuccess: boolean
  data: { commit_message: string } | undefined
  error: Error | null
}


type CommitState = {
  mutate: ReturnType<typeof vi.fn>
  isPending: boolean
  isError: boolean
  isSuccess: boolean
  data: { commit_sha: string; commit_subject: string; signed: boolean } | undefined
  error: Error | null
}


type PushState = {
  mutate: ReturnType<typeof vi.fn>
  mutateAsync: ReturnType<typeof vi.fn>
  isPending: boolean
  isError: boolean
  isSuccess: boolean
  data: { pushed_sha: string; remote_ref: string; protection_unreadable_because?: string } | undefined
  error: Error | null
}


type CreateMrState = {
  mutate: ReturnType<typeof vi.fn>
  mutateAsync: ReturnType<typeof vi.fn>
  isPending: boolean
  isError: boolean
  isSuccess: boolean
  data:
    | {
        provider_mr_id: string
        number: number
        web_url: string
        mr_state: string
        source_branch: string
        target_branch: string
      }
    | undefined
  error: Error | null
}


function makeState(overrides: Partial<SuggestState> = {}): SuggestState {
  return {
    mutate: vi.fn(),
    isPending: false,
    isError: false,
    isSuccess: false,
    data: undefined,
    error: null,
    ...overrides,
  }
}


function makeCommitState(overrides: Partial<CommitState> = {}): CommitState {
  return {
    mutate: vi.fn(),
    isPending: false,
    isError: false,
    isSuccess: false,
    data: undefined,
    error: null,
    ...overrides,
  }
}


function makePushState(overrides: Partial<PushState> = {}): PushState {
  return {
    mutate: vi.fn(),
    mutateAsync: vi.fn().mockResolvedValue({
      pushed_sha: '0123456789abcdef0123456789abcdef01234567',
      remote_ref: 'refs/heads/main',
    }),
    isPending: false,
    isError: false,
    isSuccess: false,
    data: undefined,
    error: null,
    ...overrides,
  }
}


function makeCreateMrState(overrides: Partial<CreateMrState> = {}): CreateMrState {
  return {
    mutate: vi.fn(),
    mutateAsync: vi.fn().mockResolvedValue({
      provider_mr_id: '42',
      number: 42,
      web_url: 'https://github.com/acme/alpha/pull/42',
      mr_state: 'open',
      source_branch: 'feat-foo',
      target_branch: 'main',
    }),
    isPending: false,
    isError: false,
    isSuccess: false,
    data: undefined,
    error: null,
    ...overrides,
  }
}


beforeEach(() => {
  mockUseSuggest.mockReset()
  mockUseCommit.mockReset()
  mockUsePush.mockReset()
  // Default Commit state for tests that only care about Suggest
  // behaviour — they get a quiescent commit hook automatically.
  mockUseCommit.mockReturnValue(makeCommitState())
  // Default Push state — quiescent so existing tests don't trip on
  // an undefined hook.  Tests that exercise push override this.
  mockUsePush.mockReturnValue(makePushState())
  // Default Create MR state — quiescent so existing tests render
  // without the new hook crashing on missing mock.
  mockUseCreateMr.mockReset()
  mockUseCreateMr.mockReturnValue(makeCreateMrState())
  // Default pre-commit-check state — quiescent (idle); the station only
  // renders when a precommitConfig prop yields a command.
  mockUsePrecheck.mockReset()
  mockUsePrecheck.mockReturnValue({
    isPending: false, isError: false, error: null, data: undefined,
    mutate: vi.fn(),
  })
  // Default to admin — the override-path test relies on this; the
  // non-admin variant flips it to false at the start of its case.
  mockUseAuth.mockReset()
  mockUseAuth.mockReturnValue({ isAdmin: true })
  mockMayChangeCode = true
  vi.mocked(toast.success).mockReset()
  vi.mocked(toast.error).mockReset()
})


describe('CommitBottomBar — header strip', () => {
  it('says no message is drafted yet, without a numbered console breadcrumb', () => {
    mockUseSuggest.mockReturnValue(makeState())
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.queryByText(/03 \//)).not.toBeInTheDocument()
    expect(screen.getByTestId('commit-bottom-bar-status')).toHaveTextContent(/^No message yet$/)
  })

  it('shows "generating…" while the mutation is pending', () => {
    mockUseSuggest.mockReturnValue(makeState({ isPending: true }))
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-status')).toHaveTextContent(/generating/i)
  })

  it('shows "draft ready" after a successful generation', () => {
    mockUseSuggest.mockReturnValue(
      makeState({
        isSuccess: true,
        data: { commit_message: 'feat(x): hi' },
      }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-status')).toHaveTextContent(/draft ready/i)
  })

  it('shows "error" when the mutation failed', () => {
    mockUseSuggest.mockReturnValue(
      makeState({ isError: true, error: new Error('agent unreachable') }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-status')).toHaveTextContent(/^error$/i)
  })
})


describe('CommitBottomBar — Generate button', () => {
  it('calls mutate({ task_id, include_untracked: true }) on click', () => {
    const mutate = vi.fn()
    mockUseSuggest.mockReturnValue(makeState({ mutate }))
    render(<CommitBottomBar taskId="task-99" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-generate'))
    expect(mutate).toHaveBeenCalledOnce()
    expect(mutate).toHaveBeenCalledWith({ task_id: 'task-99', include_untracked: true })
  })

  it('Generate is disabled while a generation is pending', () => {
    mockUseSuggest.mockReturnValue(makeState({ isPending: true }))
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-generate')).toBeDisabled()
  })

  it('label flips to "regenerate" once a draft is ready', () => {
    mockUseSuggest.mockReturnValue(
      makeState({
        isSuccess: true,
        data: { commit_message: 'feat: x' },
      }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-generate')).toHaveTextContent(/regenerate/i)
  })
})


describe('CommitBottomBar — textarea', () => {
  it('starts empty and becomes editable', () => {
    mockUseSuggest.mockReturnValue(makeState())
    render(<CommitBottomBar taskId="task-1" />)
    const ta = screen.getByTestId('commit-bottom-bar-textarea') as HTMLTextAreaElement
    expect(ta.value).toBe('')
    fireEvent.change(ta, { target: { value: 'manual draft' } })
    expect(ta.value).toBe('manual draft')
  })

  it('preloads the model commit_message after success', () => {
    mockUseSuggest.mockReturnValue(
      makeState({
        isSuccess: true,
        data: { commit_message: 'feat(workspace): glue end-to-end' },
      }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    const ta = screen.getByTestId('commit-bottom-bar-textarea') as HTMLTextAreaElement
    expect(ta.value).toBe('feat(workspace): glue end-to-end')
  })

  it('is disabled while a generation is pending', () => {
    mockUseSuggest.mockReturnValue(makeState({ isPending: true }))
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-textarea')).toBeDisabled()
  })

  it('flips status to "edited" after the operator tweaks a generated draft', () => {
    mockUseSuggest.mockReturnValue(
      makeState({
        isSuccess: true,
        data: { commit_message: 'feat: x' },
      }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    const ta = screen.getByTestId('commit-bottom-bar-textarea') as HTMLTextAreaElement
    fireEvent.change(ta, { target: { value: 'feat(scope): edited' } })
    expect(screen.getByTestId('commit-bottom-bar-status')).toHaveTextContent(/edited/i)
  })
})


describe('CommitBottomBar — error banner', () => {
  it('renders the error message when the mutation failed', () => {
    mockUseSuggest.mockReturnValue(
      makeState({
        isError: true,
        error: new Error('agent-gateway dispatch failed (UNAVAILABLE)'),
      }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    const banner = screen.getByTestId('commit-bottom-bar-error')
    expect(banner).toHaveTextContent(/agent-gateway dispatch failed/i)
    expect(banner).toHaveAttribute('role', 'alert')
  })

  it('does NOT render the error banner when the mutation is idle', () => {
    mockUseSuggest.mockReturnValue(makeState())
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.queryByTestId('commit-bottom-bar-error')).not.toBeInTheDocument()
  })
})


describe('CommitBottomBar — Commit button (T8.2.d.1.d wired)', () => {
  it('Commit is disabled when draft is empty (idle state)', () => {
    mockUseSuggest.mockReturnValue(makeState())
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-commit')).toBeDisabled()
  })

  it('Commit becomes enabled once a draft is ready', () => {
    mockUseSuggest.mockReturnValue(
      makeState({
        isSuccess: true,
        data: { commit_message: 'feat: x' },
      }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-commit')).toBeEnabled()
  })

  it('Commit is disabled while a Suggest generation is pending', () => {
    mockUseSuggest.mockReturnValue(makeState({ isPending: true }))
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-commit')).toBeDisabled()
  })

  it('Commit is disabled while a Commit mutation is pending', () => {
    mockUseSuggest.mockReturnValue(
      makeState({
        isSuccess: true,
        data: { commit_message: 'feat: x' },
      }),
    )
    mockUseCommit.mockReturnValue(makeCommitState({ isPending: true }))
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-commit')).toBeDisabled()
  })

  it('label flips to "committing" while Commit mutation is pending', () => {
    mockUseSuggest.mockReturnValue(
      makeState({
        isSuccess: true,
        data: { commit_message: 'feat: x' },
      }),
    )
    mockUseCommit.mockReturnValue(makeCommitState({ isPending: true }))
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-commit')).toHaveTextContent(
      /committing/i,
    )
  })

  it('clicking Commit calls mutate({ task_id, message }) with the trimmed draft', () => {
    const commitMutate = vi.fn()
    mockUseSuggest.mockReturnValue(
      makeState({
        isSuccess: true,
        data: { commit_message: '  feat(workspace): wire commit\n\nbody  ' },
      }),
    )
    mockUseCommit.mockReturnValue(
      makeCommitState({ mutate: commitMutate }),
    )
    render(<CommitBottomBar taskId="task-99" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-commit'))
    expect(commitMutate).toHaveBeenCalledOnce()
    expect(commitMutate).toHaveBeenCalledWith({
      task_id: 'task-99',
      message: 'feat(workspace): wire commit\n\nbody',
    })
  })

  it('clicking Commit with empty trimmed draft is a no-op', () => {
    const commitMutate = vi.fn()
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(makeCommitState({ mutate: commitMutate }))
    render(<CommitBottomBar taskId="task-1" />)
    // The button is disabled, so a click shouldn't fire — but exercise
    // the guard explicitly in case styling drift ever re-enables it.
    fireEvent.click(screen.getByTestId('commit-bottom-bar-commit'))
    expect(commitMutate).not.toHaveBeenCalled()
  })
})


describe('CommitBottomBar — status pill (T8.2.d.1.d additions)', () => {
  it('shows "committing…" while the Commit mutation is pending', () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(makeCommitState({ isPending: true }))
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-status')).toHaveTextContent(
      /committing/i,
    )
  })

  it('shows "committed" after a successful Commit', () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'abcdef0123456789abcdef0123456789abcdef01',
          commit_subject: 'feat: x',
          signed: false,
        },
      }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-status')).toHaveTextContent(
      /committed/i,
    )
  })

  it('flips to "error" when Commit fails', () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isError: true,
        error: new Error('nothing to commit (working tree clean)'),
      }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-status')).toHaveTextContent(
      /error/i,
    )
  })
})


describe('CommitBottomBar — Commit success UX', () => {
  it('fires a success toast with the SHA + subject after a Commit', () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'abcdef0123456789abcdef0123456789abcdef01',
          commit_subject: 'feat(workspace): wire commit',
          signed: false,
        },
      }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    expect(toast.success).toHaveBeenCalledOnce()
    const message = vi.mocked(toast.success).mock.calls[0][0]
    expect(message).toContain('abcdef0')
    expect(message).toContain('feat(workspace): wire commit')
  })

  it('appends a "signed" marker to the toast when commit was signed', () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'abcdef0123456789abcdef0123456789abcdef01',
          commit_subject: 'feat: x',
          signed: true,
        },
      }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    const message = vi.mocked(toast.success).mock.calls[0][0] as string
    expect(message.toLowerCase()).toContain('signed')
  })

  it('shows the signed badge when commit was signed', () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'abcdef0123456789abcdef0123456789abcdef01',
          commit_subject: 'feat: x',
          signed: true,
        },
      }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    expect(
      screen.getByTestId('commit-bottom-bar-signed-badge'),
    ).toBeInTheDocument()
  })

  it('does NOT render the signed badge when commit was not signed', () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'abcdef0123456789abcdef0123456789abcdef01',
          commit_subject: 'feat: x',
          signed: false,
        },
      }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    expect(
      screen.queryByTestId('commit-bottom-bar-signed-badge'),
    ).not.toBeInTheDocument()
  })
})


describe('CommitBottomBar — Commit error UX', () => {
  it('renders the commit error in the inline banner', () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isError: true,
        error: new Error('nothing to commit (working tree clean): ...'),
      }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    const banner = screen.getByTestId('commit-bottom-bar-error')
    expect(banner).toHaveTextContent(/nothing to commit/i)
  })

  it('Commit error takes precedence over a stale Suggest error', () => {
    mockUseSuggest.mockReturnValue(
      makeState({
        isError: true,
        error: new Error('stale suggest error'),
      }),
    )
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isError: true,
        error: new Error('fresh commit error'),
      }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    const banner = screen.getByTestId('commit-bottom-bar-error')
    expect(banner).toHaveTextContent(/fresh commit error/i)
    expect(banner).not.toHaveTextContent(/stale suggest error/i)
  })
})


describe('CommitBottomBar — collapse / expand', () => {
  it('clicking collapse hides the body, click again restores it', () => {
    mockUseSuggest.mockReturnValue(makeState())
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('commit-bottom-bar-collapse'))
    expect(screen.queryByTestId('commit-bottom-bar')).not.toBeInTheDocument()
    expect(screen.getByTestId('commit-bottom-bar-collapsed')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('commit-bottom-bar-collapsed'))
    expect(screen.getByTestId('commit-bottom-bar')).toBeInTheDocument()
  })

  it('respects defaultOpen=false', () => {
    mockUseSuggest.mockReturnValue(makeState())
    render(<CommitBottomBar taskId="task-1" defaultOpen={false} />)
    expect(screen.getByTestId('commit-bottom-bar-collapsed')).toBeInTheDocument()
    expect(screen.queryByTestId('commit-bottom-bar')).not.toBeInTheDocument()
  })
})


// ---------------------------------------------------------------------------
// T8.3.5.b.2 — Push station + policy gate integration
// ---------------------------------------------------------------------------


describe('CommitBottomBar — push station visibility', () => {
  it('push station is hidden only on a CONFIRMED zero', () => {
    // Withholding the station needs proof that there is nothing to send.
    // ``0`` with a basis is that proof; ``0`` from an older gateway that sends
    // no basis is too — the pre-basis agent returned -1 on every failure, so a
    // zero from it is a genuine sync.
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(makeCommitState())
    const { rerender } = render(
      <CommitBottomBar
        taskId="task-1"
        branch="main"
        commitsAhead={0}
        commitsAheadBasis="upstream"
      />,
    )
    expect(
      screen.queryByTestId('commit-bottom-bar-push-station'),
    ).not.toBeInTheDocument()
    rerender(
      <CommitBottomBar taskId="task-1" branch="main" commitsAhead={0} />,
    )
    expect(
      screen.queryByTestId('commit-bottom-bar-push-station'),
    ).not.toBeInTheDocument()
  })

  it('push station appears when commitsAhead > 0 even without a fresh commit', () => {
    // Operator returned to a stale task with unpushed local commits —
    // the FilesModePane "N commits ahead — push to publish" line
    // promises the action is available, so the push button must
    // actually render without forcing a redundant in-session commit.
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(makeCommitState())
    render(
      <CommitBottomBar
        taskId="task-1"
        branch="main"
        commitsAhead={2}
        commitsAheadBasis="upstream"
      />,
    )
    expect(
      screen.getByTestId('commit-bottom-bar-push-station'),
    ).toBeInTheDocument()
    expect(screen.getByTestId('commit-bottom-bar-push')).toBeInTheDocument()
    expect(screen.getByTestId('commit-bottom-bar-push')).toHaveAttribute(
      'title',
      expect.stringContaining('2 commits ahead of the remote'),
    )
  })

  it('push station appears when the count is UNAVAILABLE, and says so', () => {
    // The regression this whole change exists for.  A task branch made by
    // `git checkout -b` has no upstream, and `git push` without `-u` never
    // adds one, so `@{upstream}..HEAD` answered -1 forever — and the station
    // hid on -1, leaving `commit.isSuccess` (this browser session only) as the
    // only route to Push.  Unknown must now OFFER the push and name itself.
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(makeCommitState())
    const { rerender } = render(
      <CommitBottomBar taskId="task-1" branch="main" commitsAhead={-1} />,
    )
    expect(
      screen.getByTestId('commit-bottom-bar-push-station'),
    ).toBeInTheDocument()
    expect(screen.getByTestId('commit-bottom-bar-push')).toHaveAttribute(
      'title',
      expect.stringContaining('unpushed count unavailable'),
    )
    // Same for a basis that explicitly says nobody could measure it.
    rerender(
      <CommitBottomBar
        taskId="task-1"
        branch="main"
        commitsAhead={-1}
        commitsAheadBasis="unknown"
      />,
    )
    expect(
      screen.getByTestId('commit-bottom-bar-push-station'),
    ).toBeInTheDocument()
    // …and when the prop is absent altogether (migration window).
    rerender(<CommitBottomBar taskId="task-1" branch="main" />)
    expect(
      screen.getByTestId('commit-bottom-bar-push-station'),
    ).toBeInTheDocument()
  })

  it('the push tooltip carries the BASIS, not just the count', () => {
    // "3 ahead of the remote" and "3 commits on a branch the remote has never
    // seen" call for the same click and mean different things.
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(makeCommitState())
    render(
      <CommitBottomBar
        taskId="task-1"
        branch="feature/x"
        commitsAhead={3}
        commitsAheadBasis="branch_absent"
      />,
    )
    expect(screen.getByTestId('commit-bottom-bar-push')).toHaveAttribute(
      'title',
      expect.stringContaining('branch not on the remote yet'),
    )
  })

  it('push station appears after a successful commit', () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'abc1234567890abc1234567890abc1234567890a',
          commit_subject: 'feat(scope): wire',
          signed: false,
        },
      }),
    )
    render(<CommitBottomBar taskId="task-1" branch="main" />)
    expect(
      screen.getByTestId('commit-bottom-bar-push-station'),
    ).toBeInTheDocument()
    expect(screen.getByTestId('commit-bottom-bar-push')).toBeInTheDocument()
  })

  it('push station stays hidden when branch prop is absent (graceful)', () => {
    // Migration window — TaskDetailPage wires the branch through, but
    // a defensive fallback keeps the bar usable even without it.
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'a'.repeat(40),
          commit_subject: 'feat: x',
          signed: false,
        },
      }),
    )
    render(<CommitBottomBar taskId="task-1" />)
    expect(
      screen.queryByTestId('commit-bottom-bar-push-station'),
    ).not.toBeInTheDocument()
  })

  it('renders the · 04 / push numbered breadcrumb', () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'a'.repeat(40),
          commit_subject: 'feat: x',
          signed: false,
        },
      }),
    )
    render(<CommitBottomBar taskId="task-1" branch="main" />)
    const station = screen.getByTestId('commit-bottom-bar-push-station')
    expect(station).not.toHaveTextContent(/04 \//)
    expect(station).toHaveTextContent(/Push/)
  })

  it('shows "ready" status pill when push has not started', () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'a'.repeat(40),
          commit_subject: 'feat: x',
          signed: false,
        },
      }),
    )
    render(<CommitBottomBar taskId="task-1" branch="main" />)
    expect(screen.getByTestId('commit-bottom-bar-push-status')).toHaveTextContent(
      /ready/i,
    )
  })
})


describe('CommitBottomBar — push happy path', () => {
  it('clicking push fires mutateAsync with branch + empty confirmed_reasons', async () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'a'.repeat(40),
          commit_subject: 'feat: x',
          signed: false,
        },
      }),
    )
    const pushState = makePushState()
    mockUsePush.mockReturnValue(pushState)

    render(<CommitBottomBar taskId="task-1" branch="feat-foo" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-push'))

    // Drain the microtask queue so the mutateAsync resolves before
    // we assert.
    await Promise.resolve()
    await Promise.resolve()

    expect(pushState.mutateAsync).toHaveBeenCalledTimes(1)
    expect(pushState.mutateAsync).toHaveBeenCalledWith({
      task_id: 'task-1',
      body: { branch: 'feat-foo', force_push: false, confirmed_reasons: [] },
    })
  })

  it('toasts a success message with the short SHA + remote ref on 200', async () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'a'.repeat(40),
          commit_subject: 'feat: x',
          signed: false,
        },
      }),
    )
    const pushState = makePushState({
      mutateAsync: vi.fn().mockResolvedValue({
        pushed_sha: '1234567890abcdef1234567890abcdef12345678',
        remote_ref: 'refs/heads/feat-foo',
      }),
    })
    mockUsePush.mockReturnValue(pushState)

    render(<CommitBottomBar taskId="task-1" branch="feat-foo" />)
    // Existing commit success useEffect already toasts once on mount
    // (commit.isSuccess=true was injected via the mock).  Reset so
    // we measure the push toast specifically.
    vi.mocked(toast.success).mockClear()

    fireEvent.click(screen.getByTestId('commit-bottom-bar-push'))

    await Promise.resolve()
    await Promise.resolve()

    expect(vi.mocked(toast.success)).toHaveBeenCalledTimes(1)
    const message = vi.mocked(toast.success).mock.calls[0][0] as string
    expect(message).toMatch(/Pushed 1234567/)
    expect(message).toMatch(/refs\/heads\/feat-foo/)
  })

  it('a failed push toasts the SERVER\'s reason, not the HTTP status', async () => {
    // 2026-08-21: this toast read "Push failed: Request failed with status
    // code 503" three times in a row while the gateway was answering with the
    // git error AND the command that fixes it. axios puts the status restated
    // on `.message`; the actionable half is in `detail`.
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'a'.repeat(40),
          commit_subject: 'feat: x',
          signed: false,
        },
      }),
    )
    const axiosLike = Object.assign(
      new Error('Request failed with status code 409'),
      {
        isAxiosError: true,
        response: {
          status: 409,
          data: {
            detail:
              'push blocked by remote transport: git push failed (exit 128) '
              + '(non-retryable — SSH host-key/auth failure): Host key '
              + "verification failed. Remove it: `git config --global "
              + "--unset-all 'url.git@<host>:.insteadOf'` for that user.",
          },
        },
      },
    )
    mockUsePush.mockReturnValue(
      makePushState({ mutateAsync: vi.fn().mockRejectedValue(axiosLike) }),
    )

    render(<CommitBottomBar taskId="task-1" branch="feat-foo" />)
    vi.mocked(toast.error).mockClear()

    fireEvent.click(screen.getByTestId('commit-bottom-bar-push'))
    await Promise.resolve()
    await Promise.resolve()

    expect(vi.mocked(toast.error)).toHaveBeenCalledTimes(1)
    const message = vi.mocked(toast.error).mock.calls[0][0] as string
    expect(message).toContain('Host key verification failed')
    expect(message).toContain('--unset-all')
    expect(message).not.toContain('status code')
  })

  it('shows "transmitting…" status pill while push is in flight', () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'a'.repeat(40),
          commit_subject: 'feat: x',
          signed: false,
        },
      }),
    )
    mockUsePush.mockReturnValue(makePushState({ isPending: true }))

    render(<CommitBottomBar taskId="task-1" branch="main" />)
    expect(screen.getByTestId('commit-bottom-bar-push-status')).toHaveTextContent(
      /pushing/i,
    )
    expect(screen.getByTestId('commit-bottom-bar-push')).toBeDisabled()
  })

  it('shows "pushed" status pill on success', () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'a'.repeat(40),
          commit_subject: 'feat: x',
          signed: false,
        },
      }),
    )
    mockUsePush.mockReturnValue(
      makePushState({
        isSuccess: true,
        data: { pushed_sha: 'b'.repeat(40), remote_ref: 'refs/heads/main' },
      }),
    )

    render(<CommitBottomBar taskId="task-1" branch="main" />)
    expect(screen.getByTestId('commit-bottom-bar-push-status')).toHaveTextContent(
      /pushed/i,
    )
    expect(screen.queryByTestId('push-rules-unread')).toBeNull()
  })

  it('says after a push that Council did not check branch rules the forge kept hidden', () => {
    // ADR-213: Bitbucket shows a branch's restrictions only to a repository admin; the push is not
    // blocked, and the person learns that the forge alone judged it.
    const blind = "Bitbucket did not show this connection the branch's restrictions"
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: { commit_sha: 'a'.repeat(40), commit_subject: 'feat: x', signed: false },
      }),
    )
    mockUsePush.mockReturnValue(
      makePushState({
        isSuccess: true,
        data: {
          pushed_sha: 'b'.repeat(40), remote_ref: 'refs/heads/main',
          protection_unreadable_because: blind,
        },
      }),
    )

    render(<CommitBottomBar taskId="task-1" branch="main" />)

    expect(screen.getByTestId('push-rules-unread')).toHaveTextContent(blind)
  })
})


describe('CommitBottomBar — push policy gate', () => {
  it('opens the policy modal on PushPolicyViolationError (confirmations_missing)', async () => {
    // Real error class re-exported from the use-tasks mock — see top
    // of file.  Import through the mock so the instanceof check inside
    // CommitBottomBar discriminates correctly.
    const { PushPolicyViolationError } = await import('../api/use-tasks')

    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'a'.repeat(40),
          commit_subject: 'feat: x',
          signed: false,
        },
      }),
    )
    mockUsePush.mockReturnValue(
      makePushState({
        mutateAsync: vi.fn().mockRejectedValue(
          new PushPolicyViolationError({
            type: 'confirmations_missing',
            reasons: ['protected_branch'],
            message: 'push requires confirmations: reasons=protected_branch',
          }),
        ),
      }),
    )

    render(<CommitBottomBar taskId="task-1" branch="main" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-push'))

    // Modal renders into a Radix portal — query off body via waitFor
    // so the rejected promise + setState chain has time to resolve.
    await waitFor(() => {
      expect(
        document.body.querySelector('[data-testid="push-policy-modal"]'),
      ).not.toBeNull()
    })
    const modal = document.body.querySelector(
      '[data-testid="push-policy-modal"]',
    )
    expect(modal).toHaveTextContent(/needs your confirmation/i)
  })

  it('opens the policy modal on PushPolicyViolationError (policy_blocked)', async () => {
    const { PushPolicyViolationError } = await import('../api/use-tasks')

    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'a'.repeat(40),
          commit_subject: 'feat: x',
          signed: false,
        },
      }),
    )
    mockUsePush.mockReturnValue(
      makePushState({
        mutateAsync: vi.fn().mockRejectedValue(
          new PushPolicyViolationError({
            type: 'policy_blocked',
            reasons: ['force_push_disallowed'],
            message: 'push blocked by policy: reasons=force_push_disallowed',
          }),
        ),
      }),
    )

    render(<CommitBottomBar taskId="task-1" branch="main" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-push'))

    await waitFor(() => {
      expect(
        document.body.querySelector('[data-testid="push-policy-modal"]'),
      ).not.toBeNull()
    })
    const modal = document.body.querySelector(
      '[data-testid="push-policy-modal"]',
    )
    expect(modal).toHaveTextContent(/blocked by branch protection/i)
  })

  it('shows toast.error for non-policy errors (does NOT open modal)', async () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'a'.repeat(40),
          commit_subject: 'feat: x',
          signed: false,
        },
      }),
    )
    mockUsePush.mockReturnValue(
      makePushState({
        mutateAsync: vi.fn().mockRejectedValue(new Error('forge unreachable')),
      }),
    )

    render(<CommitBottomBar taskId="task-1" branch="main" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-push'))

    await waitFor(() => {
      expect(vi.mocked(toast.error)).toHaveBeenCalledTimes(1)
    })
    const message = vi.mocked(toast.error).mock.calls[0][0] as string
    expect(message).toMatch(/forge unreachable/i)
    expect(
      document.body.querySelector('[data-testid="push-policy-modal"]'),
    ).toBeNull()
  })
})


// ---------------------------------------------------------------------------
// T-WD-011 — pre-MR critical-smell gate
// ---------------------------------------------------------------------------


describe('CommitBottomBar — critical-smell gate', () => {
  function readyToPushCommitState() {
    return makeCommitState({
      isSuccess: true,
      data: {
        commit_sha: 'a'.repeat(40),
        commit_subject: 'feat: x',
        signed: false,
      },
    })
  }

  function smellDetail() {
    return {
      type: 'smell_delta_violation' as const,
      violations: [
        {
          smell_type: 'god_class',
          severity: 'critical',
          description: 'too big',
          file_path: 'src/foo.py',
          entity_fqn: 'proj::module/src.foo',
        },
      ],
      message: 'push blocked by critical smells: ...',
    }
  }

  it('opens the smell-delta modal on SmellDeltaViolationError', async () => {
    const { SmellDeltaViolationError } = await import('../api/use-tasks')
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(readyToPushCommitState())
    mockUsePush.mockReturnValue(
      makePushState({
        mutateAsync: vi.fn().mockRejectedValue(
          new SmellDeltaViolationError(smellDetail()),
        ),
      }),
    )

    render(<CommitBottomBar taskId="task-1" branch="main" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-push'))

    await waitFor(() => {
      expect(
        document.body.querySelector('[data-testid="smell-delta-modal"]'),
      ).not.toBeNull()
    })
    const modal = document.body.querySelector(
      '[data-testid="smell-delta-modal"]',
    )
    expect(modal).toHaveTextContent(/push blocked/i)
    // Sibling modals must NOT have opened.
    expect(
      document.body.querySelector('[data-testid="must-convention-modal"]'),
    ).toBeNull()
    expect(
      document.body.querySelector('[data-testid="push-policy-modal"]'),
    ).toBeNull()
  })

  it('smell-delta modal has no override button regardless of admin role', async () => {
    const { SmellDeltaViolationError } = await import('../api/use-tasks')
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(readyToPushCommitState())
    mockUsePush.mockReturnValue(
      makePushState({
        mutateAsync: vi.fn().mockRejectedValue(
          new SmellDeltaViolationError(smellDetail()),
        ),
      }),
    )
    // Even as admin (default in this file's beforeEach), override is
    // unavailable for smell-delta — by design (no bypass for
    // structural defects).
    mockUseAuth.mockReturnValue({ isAdmin: true })

    render(<CommitBottomBar taskId="task-1" branch="main" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-push'))

    await waitFor(() => {
      expect(
        document.body.querySelector('[data-testid="smell-delta-modal"]'),
      ).not.toBeNull()
    })
    expect(
      document.body.querySelector('[data-testid="smell-delta-modal-override"]'),
    ).toBeNull()
  })
})


// ---------------------------------------------------------------------------
// Create MR button (T8.4)
// ---------------------------------------------------------------------------


describe('CommitBottomBar — Create MR button (T8.4)', () => {
  beforeEach(() => {
    mockUseSuggest.mockReturnValue(makeState())
  })

  it('does NOT render the Create MR button before push lands', () => {
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: { commit_sha: 'abc1234', commit_subject: 'feat: foo', signed: false },
      }),
    )
    mockUsePush.mockReturnValue(makePushState({ isSuccess: false }))
    render(<CommitBottomBar taskId="task-1" branch="feat-foo" />)
    expect(
      screen.queryByTestId('commit-bottom-bar-create-mr'),
    ).not.toBeInTheDocument()
  })

  it('renders the Create MR button after push success', () => {
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: { commit_sha: 'abc1234', commit_subject: 'feat: foo', signed: false },
      }),
    )
    mockUsePush.mockReturnValue(
      makePushState({
        isSuccess: true,
        data: { pushed_sha: 'a'.repeat(40), remote_ref: 'refs/heads/feat-foo' },
      }),
    )
    render(<CommitBottomBar taskId="task-1" branch="feat-foo" />)
    expect(
      screen.getByTestId('commit-bottom-bar-create-mr'),
    ).toBeInTheDocument()
  })

  it('opens the dialog when Create MR is clicked', () => {
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: { commit_sha: 'abc1234', commit_subject: 'feat: foo', signed: false },
      }),
    )
    mockUsePush.mockReturnValue(
      makePushState({
        isSuccess: true,
        data: { pushed_sha: 'a'.repeat(40), remote_ref: 'refs/heads/feat-foo' },
      }),
    )
    render(<CommitBottomBar taskId="task-1" branch="feat-foo" />)
    expect(
      document.body.querySelector('[data-testid="create-mr-dialog"]'),
    ).toBeNull()

    fireEvent.click(screen.getByTestId('commit-bottom-bar-create-mr'))

    expect(
      document.body.querySelector('[data-testid="create-mr-dialog"]'),
    ).not.toBeNull()
  })

  it('seeds the dialog title from the just-committed subject', () => {
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: {
          commit_sha: 'abc1234',
          commit_subject: 'feat(scope): hello world',
          signed: false,
        },
      }),
    )
    mockUsePush.mockReturnValue(
      makePushState({
        isSuccess: true,
        data: { pushed_sha: 'a'.repeat(40), remote_ref: 'refs/heads/feat-foo' },
      }),
    )
    render(<CommitBottomBar taskId="task-1" branch="feat-foo" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-create-mr'))
    const titleInput = document.body.querySelector(
      '[data-testid="create-mr-dialog-title"]',
    ) as HTMLInputElement
    expect(titleInput.value).toBe('feat(scope): hello world')
  })

  it('forwards default target branch into the dialog', () => {
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: { commit_sha: 'abc', commit_subject: 'feat: foo', signed: false },
      }),
    )
    mockUsePush.mockReturnValue(
      makePushState({
        isSuccess: true,
        data: { pushed_sha: 'a'.repeat(40), remote_ref: 'refs/heads/feat-foo' },
      }),
    )
    render(
      <CommitBottomBar
        taskId="task-1"
        branch="feat-foo"
        defaultTargetBranch="develop"
      />,
    )
    fireEvent.click(screen.getByTestId('commit-bottom-bar-create-mr'))
    const targetInput = document.body.querySelector(
      '[data-testid="create-mr-dialog-target"]',
    ) as HTMLInputElement
    expect(targetInput.value).toBe('develop')
  })

  it('fires the mutation and toasts on submit', async () => {
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: { commit_sha: 'abc', commit_subject: 'feat: foo', signed: false },
      }),
    )
    mockUsePush.mockReturnValue(
      makePushState({
        isSuccess: true,
        data: { pushed_sha: 'a'.repeat(40), remote_ref: 'refs/heads/feat-foo' },
      }),
    )
    const mutateAsync = vi.fn().mockResolvedValue({
      provider_mr_id: '42',
      number: 42,
      web_url: 'https://github.com/acme/alpha/pull/42',
      mr_state: 'open',
      source_branch: 'feat-foo',
      target_branch: 'main',
    })
    mockUseCreateMr.mockReturnValue(makeCreateMrState({ mutateAsync }))

    render(<CommitBottomBar taskId="task-1" branch="feat-foo" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-create-mr'))
    fireEvent.click(screen.getByTestId('create-mr-dialog-submit'))

    await waitFor(() => {
      expect(mutateAsync).toHaveBeenCalledTimes(1)
    })
    expect(mutateAsync).toHaveBeenCalledWith({
      task_id: 'task-1',
      body: {
        title: 'feat: foo',
        description: '',
        target_branch: 'main',
      },
    })
    // toast.success may fire twice — once from the commit-success
    // useEffect (existing T8.2.d.1.d behaviour, runs on mount because
    // commit.isSuccess is already true), and once from the create-MR
    // success path.  Assert that at least one of the calls is the MR
    // toast rather than pinning the exact count.
    await waitFor(() => {
      const messages = vi
        .mocked(toast.success)
        .mock.calls.map((call) => String(call[0]))
      expect(messages.some((m) => /Opened MR #42 → main/.test(m))).toBe(true)
    })
  })

  it('replaces the create button with a "view MR" link after success', async () => {
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: { commit_sha: 'abc', commit_subject: 'feat: foo', signed: false },
      }),
    )
    mockUsePush.mockReturnValue(
      makePushState({
        isSuccess: true,
        data: { pushed_sha: 'a'.repeat(40), remote_ref: 'refs/heads/feat-foo' },
      }),
    )
    const mutateAsync = vi.fn().mockResolvedValue({
      provider_mr_id: '42',
      number: 42,
      web_url: 'https://github.com/acme/alpha/pull/42',
      mr_state: 'open',
      source_branch: 'feat-foo',
      target_branch: 'main',
    })
    mockUseCreateMr.mockReturnValue(makeCreateMrState({ mutateAsync }))

    render(<CommitBottomBar taskId="task-1" branch="feat-foo" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-create-mr'))
    fireEvent.click(screen.getByTestId('create-mr-dialog-submit'))

    await waitFor(() => {
      expect(
        screen.queryByTestId('commit-bottom-bar-mr-link'),
      ).toBeInTheDocument()
    })
    const link = screen.getByTestId('commit-bottom-bar-mr-link') as HTMLAnchorElement
    expect(link.href).toBe('https://github.com/acme/alpha/pull/42')
    expect(link).toHaveTextContent(/#42/)
    // Create button is gone
    expect(
      screen.queryByTestId('commit-bottom-bar-create-mr'),
    ).not.toBeInTheDocument()
  })

  it('shows an error toast and keeps the dialog open on failure', async () => {
    mockUseCommit.mockReturnValue(
      makeCommitState({
        isSuccess: true,
        data: { commit_sha: 'abc', commit_subject: 'feat: foo', signed: false },
      }),
    )
    mockUsePush.mockReturnValue(
      makePushState({
        isSuccess: true,
        data: { pushed_sha: 'a'.repeat(40), remote_ref: 'refs/heads/feat-foo' },
      }),
    )
    const mutateAsync = vi
      .fn()
      .mockRejectedValue(new Error('forge unreachable'))
    mockUseCreateMr.mockReturnValue(makeCreateMrState({ mutateAsync }))

    render(<CommitBottomBar taskId="task-1" branch="feat-foo" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-create-mr'))
    fireEvent.click(screen.getByTestId('create-mr-dialog-submit'))

    await waitFor(() => {
      expect(vi.mocked(toast.error)).toHaveBeenCalledTimes(1)
    })
    const message = vi.mocked(toast.error).mock.calls[0][0] as string
    expect(message).toMatch(/forge unreachable/i)
    // Dialog remains open so the operator can retry
    expect(
      document.body.querySelector('[data-testid="create-mr-dialog"]'),
    ).not.toBeNull()
  })
})


describe('CommitBottomBar · pre-commit check station (T8.2.d.2.e)', () => {
  beforeEach(() => {
    // The suggest hook has no module-level default — set a quiescent one so
    // the bar renders (these tests don't exercise the generate path).
    mockUseSuggest.mockReturnValue(makeState())
  })

  function precheckState(over: Record<string, unknown> = {}) {
    return {
      isPending: false,
      isError: false,
      error: null,
      data: undefined,
      mutate: vi.fn(),
      ...over,
    }
  }

  it('hides the station when no command is configured', () => {
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.queryByTestId('precommit-station')).not.toBeInTheDocument()
  })

  it('hides the station when the resolved config yields an empty command', () => {
    render(
      <CommitBottomBar
        taskId="task-1"
        precommitConfig={{ lintCommand: '', testCommand: '', runTests: false }}
      />,
    )
    expect(screen.queryByTestId('precommit-station')).not.toBeInTheDocument()
  })

  it('shows the station + run button fires the lint command', () => {
    const mutate = vi.fn()
    mockUsePrecheck.mockReturnValue(precheckState({ mutate }))
    render(
      <CommitBottomBar
        taskId="task-1"
        precommitConfig={{ lintCommand: 'make lint', testCommand: '', runTests: false }}
      />,
    )
    expect(screen.getByTestId('precommit-station')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('precommit-run'))
    expect(mutate).toHaveBeenCalledWith('make lint')
  })

  it('combines lint && test when run_tests is on', () => {
    const mutate = vi.fn()
    mockUsePrecheck.mockReturnValue(precheckState({ mutate }))
    render(
      <CommitBottomBar
        taskId="task-1"
        precommitConfig={{ lintCommand: 'make lint', testCommand: 'pytest', runTests: true }}
      />,
    )
    fireEvent.click(screen.getByTestId('precommit-run'))
    expect(mutate).toHaveBeenCalledWith('make lint && pytest')
  })

  it('renders parsed problem rows on findings (exit != 0)', () => {
    mockUsePrecheck.mockReturnValue(
      precheckState({
        data: { exit_code: 1, output: 'src/a.ts:12:5: Missing semicolon' },
      }),
    )
    render(
      <CommitBottomBar
        taskId="task-1"
        precommitConfig={{ lintCommand: 'make lint', testCommand: '', runTests: false }}
      />,
    )
    const station = screen.getByTestId('precommit-station')
    expect(station).toHaveAttribute('data-precommit-phase', 'findings')
    expect(screen.getByTestId('precommit-problems')).toHaveTextContent('Missing semicolon')
    expect(screen.getByTestId('precommit-problems')).toHaveTextContent('src/a.ts:12:5')
  })

  it('shows clean state on exit 0', () => {
    mockUsePrecheck.mockReturnValue(
      precheckState({ data: { exit_code: 0, output: '' } }),
    )
    render(
      <CommitBottomBar
        taskId="task-1"
        precommitConfig={{ lintCommand: 'make lint', testCommand: '', runTests: false }}
      />,
    )
    expect(screen.getByTestId('precommit-station')).toHaveAttribute(
      'data-precommit-phase', 'clean',
    )
  })

  it('auto-runs the check when committing (advisory, alongside commit)', () => {
    const precheckMutate = vi.fn()
    const commitMutate = vi.fn()
    mockUsePrecheck.mockReturnValue(precheckState({ mutate: precheckMutate }))
    mockUseCommit.mockReturnValue(makeCommitState({ mutate: commitMutate }))
    render(
      <CommitBottomBar
        taskId="task-1"
        precommitConfig={{ lintCommand: 'make lint', testCommand: '', runTests: false }}
      />,
    )
    fireEvent.change(screen.getByTestId('commit-bottom-bar-textarea'), {
      target: { value: 'feat: x' },
    })
    fireEvent.click(screen.getByTestId('commit-bottom-bar-commit'))
    expect(commitMutate).toHaveBeenCalledTimes(1)
    expect(precheckMutate).toHaveBeenCalledWith('make lint')
  })
})


// --------------------------------------------------------------------------- #
// Forge gate (Tier 2) — provider=local projects with no forge repo can't push #
// --------------------------------------------------------------------------- #

describe('CommitBottomBar — forge gate (Tier 2)', () => {
  // The top-level beforeEach resets (but doesn't set) the Suggest hook — give
  // it a quiescent default so the bar renders for these gate-only assertions.
  beforeEach(() => {
    mockUseSuggest.mockReturnValue(makeState())
  })

  it('replaces the push station with a connect-forge affordance when forgeLinked=false', () => {
    render(
      <CommitBottomBar
        taskId="task-1"
        branch="feat/x"
        commitsAhead={1}
        forgeLinked={false}
        projectId="p-1"
      />,
    )
    expect(screen.getByTestId('commit-bottom-bar-forge-gate')).toBeInTheDocument()
    expect(screen.getByTestId('commit-bottom-bar-connect-forge')).toBeInTheDocument()
    expect(
      screen.queryByTestId('commit-bottom-bar-push-station'),
    ).not.toBeInTheDocument()
  })

  it('shows the push station (not the gate) when forgeLinked=true', () => {
    render(
      <CommitBottomBar
        taskId="task-1"
        branch="feat/x"
        commitsAhead={1}
        forgeLinked
        projectId="p-1"
      />,
    )
    expect(screen.getByTestId('commit-bottom-bar-push-station')).toBeInTheDocument()
    expect(
      screen.queryByTestId('commit-bottom-bar-forge-gate'),
    ).not.toBeInTheDocument()
  })

  it('keeps the push station when forgeLinked is undefined (migration / unknown)', () => {
    render(<CommitBottomBar taskId="task-1" branch="feat/x" commitsAhead={1} />)
    expect(screen.getByTestId('commit-bottom-bar-push-station')).toBeInTheDocument()
    expect(
      screen.queryByTestId('commit-bottom-bar-forge-gate'),
    ).not.toBeInTheDocument()
  })

  it('shows neither the gate nor the station when there is nothing to push', () => {
    render(
      <CommitBottomBar
        taskId="task-1"
        branch="feat/x"
        commitsAhead={0}
        forgeLinked={false}
        projectId="p-1"
      />,
    )
    expect(
      screen.queryByTestId('commit-bottom-bar-forge-gate'),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByTestId('commit-bottom-bar-push-station'),
    ).not.toBeInTheDocument()
  })
})

describe('the error strip shows the cause, not the status code', () => {
  /**
   * 2026-08-10: "Generate Message" showed `ERROR: Request failed with status code
   * 500` while the gateway had actually answered
   * `runner emitted error (claude_error): success — Not logged in · Please run
   * /login`. The operator could not tell a dead VM login from a broken endpoint,
   * and the one sentence that named the fix was thrown away.
   *
   * `extractApiError` exists for exactly this and its own docstring says so; three
   * call sites in this file were still reading `error.message`.
   */
  function axiosLike(status: number, detail: unknown) {
    return {
      isAxiosError: true,
      message: `Request failed with status code ${status}`,
      response: { status, data: { detail } },
    }
  }

  it('prefers the server detail over the axios boilerplate', () => {
    const err = axiosLike(503, 'Not logged in · Please run /login')

    expect(extractApiError(err, 'Generate failed')).toBe(
      'Not logged in · Please run /login'
    )
  })

  it('unwraps a structured detail', () => {
    const err = axiosLike(412, { error: 'policy', message: 'Commits ahead of base' })

    expect(extractApiError(err, 'Commit failed')).toBe('Commits ahead of base')
  })

  it('falls back to what failed, never to the status code', () => {
    const err = axiosLike(500, undefined)

    const text = extractApiError(err, 'Generate failed')
    expect(text).toBe('Generate failed')
    expect(text).not.toContain('status code')
  })
})


describe('CommitBottomBar — push answers to Code · Edit (ADR-120)', () => {
  beforeEach(() => {
    mockUseSuggest.mockReturnValue(makeState())
  })

  it('names the grant instead of offering a push the server refuses', () => {
    mockMayChangeCode = false
    render(
      <CommitBottomBar
        taskId="task-1" branch="feat/x" commitsAhead={2} commitsAheadBasis="upstream"
        forgeLinked projectId="p-1"
      />,
    )
    expect(screen.queryByTestId('commit-bottom-bar-push')).toBeNull()
    expect(screen.getByTestId('commit-bottom-bar-push-station')).toHaveTextContent('Code · Edit')
  })

  it('offers the push to a holder (control)', () => {
    render(
      <CommitBottomBar
        taskId="task-1" branch="feat/x" commitsAhead={2} commitsAheadBasis="upstream"
        forgeLinked projectId="p-1"
      />,
    )
    expect(screen.getByTestId('commit-bottom-bar-push')).toBeInTheDocument()
  })
})


// ---------------------------------------------------------------------------
// Characterization before RF-5.2 — branches no test above held: the typed
// message across a refused commit, per-file staging, the push status after a
// policy refusal, the re-push that retires a stale MR link, and the tooltips.
// ---------------------------------------------------------------------------


vi.mock('@/features/projects/components/ConnectToForgeDialog', () => ({
  ConnectToForgeDialog: ({ projectId }: { projectId: string }) => (
    <div data-testid="connect-forge-dialog-stub">{projectId}</div>
  ),
}))


function typeMessage(text: string) {
  fireEvent.change(screen.getByTestId('commit-bottom-bar-textarea'), {
    target: { value: text },
  })
}


const committed = (signed = false) =>
  makeCommitState({
    isSuccess: true,
    data: { commit_sha: 'abc1234def', commit_subject: 'feat: foo', signed },
  })


describe('CommitBottomBar — the typed message survives until the server takes it', () => {
  beforeEach(() => {
    mockUseSuggest.mockReturnValue(makeState())
  })

  it('a refused commit keeps the typed message and names the cause', () => {
    const { rerender } = render(<CommitBottomBar taskId="task-1" />)
    typeMessage('fix: keep me')
    mockUseCommit.mockReturnValue(
      makeCommitState({ isError: true, error: new Error('agent offline') }),
    )
    rerender(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-textarea')).toHaveValue('fix: keep me')
    expect(screen.getByTestId('commit-bottom-bar-error')).toHaveTextContent('agent offline')
  })

  it('an accepted commit clears the message (control)', () => {
    const { rerender } = render(<CommitBottomBar taskId="task-1" />)
    typeMessage('fix: send me')
    mockUseCommit.mockReturnValue(committed())
    rerender(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-textarea')).toHaveValue('')
    expect(screen.getByTestId('commit-bottom-bar-status')).toHaveTextContent('Committed')
  })

  it('a generated draft replaces the textarea and reads "Draft ready" until edited', () => {
    const { rerender } = render(<CommitBottomBar taskId="task-1" />)
    mockUseSuggest.mockReturnValue(
      makeState({ isSuccess: true, data: { commit_message: 'feat: drafted' } }),
    )
    rerender(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-textarea')).toHaveValue('feat: drafted')
    expect(screen.getByTestId('commit-bottom-bar-status')).toHaveTextContent('Draft ready')
  })
})


describe('CommitBottomBar — per-file staging', () => {
  beforeEach(() => {
    mockUseSuggest.mockReturnValue(makeState())
  })

  it('the selected paths ride in both the generate and the commit bodies', () => {
    const suggest = makeState()
    const commit = makeCommitState()
    mockUseSuggest.mockReturnValue(suggest)
    mockUseCommit.mockReturnValue(commit)
    render(
      <CommitBottomBar taskId="task-1" stagedPaths={['a.ts', 'b.ts']} stagedCount={2} stageableCount={5} />,
    )
    fireEvent.click(screen.getByTestId('commit-bottom-bar-generate'))
    expect(suggest.mutate).toHaveBeenCalledWith({
      task_id: 'task-1', include_untracked: true, paths: ['a.ts', 'b.ts'],
    })
    typeMessage('  feat: partial  ')
    fireEvent.click(screen.getByTestId('commit-bottom-bar-commit'))
    expect(commit.mutate).toHaveBeenCalledWith({
      task_id: 'task-1', message: 'feat: partial', staged_paths: ['a.ts', 'b.ts'],
    })
  })

  it('an empty selection sends neither field', () => {
    const suggest = makeState()
    const commit = makeCommitState()
    mockUseSuggest.mockReturnValue(suggest)
    mockUseCommit.mockReturnValue(commit)
    render(<CommitBottomBar taskId="task-1" stagedPaths={[]} />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-generate'))
    expect(suggest.mutate).toHaveBeenCalledWith({ task_id: 'task-1', include_untracked: true })
    typeMessage('feat: all')
    fireEvent.click(screen.getByTestId('commit-bottom-bar-commit'))
    expect(commit.mutate).toHaveBeenCalledWith({ task_id: 'task-1', message: 'feat: all' })
  })

  it('the counter reads partial in amber, with the count in its title', () => {
    render(<CommitBottomBar taskId="task-1" stagedCount={2} stageableCount={5} />)
    const counter = screen.getByTestId('commit-bottom-bar-staged-counter')
    expect(counter).toHaveTextContent('2 / 5 staged')
    expect(counter.className).toContain('text-amber-700')
    expect(counter).toHaveAttribute('title', 'Committing 2 of 5 changed files')
  })

  it('the counter reads everything in muted text', () => {
    render(<CommitBottomBar taskId="task-1" stagedCount={5} stageableCount={5} />)
    const counter = screen.getByTestId('commit-bottom-bar-staged-counter')
    expect(counter.className).toContain('text-muted-foreground')
    expect(counter).toHaveAttribute('title', 'All changed files are staged for commit')
  })

  it('no counter without a staging context, or with nothing stageable', () => {
    const { rerender } = render(<CommitBottomBar taskId="task-1" />)
    expect(screen.queryByTestId('commit-bottom-bar-staged-counter')).toBeNull()
    rerender(<CommitBottomBar taskId="task-1" stagedCount={0} stageableCount={0} />)
    expect(screen.queryByTestId('commit-bottom-bar-staged-counter')).toBeNull()
  })

  it('nothing selected blocks the commit and says why', () => {
    render(<CommitBottomBar taskId="task-1" stagedCount={0} stageableCount={3} />)
    typeMessage('feat: nothing staged')
    const button = screen.getByTestId('commit-bottom-bar-commit')
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute(
      'title', 'No files selected for commit — tick at least one in the file tree',
    )
    expect(screen.getByTestId('commit-bottom-bar-staging-hint')).toHaveTextContent(
      'No files selected — tick at least one in the file list.',
    )
    expect(screen.getByTestId('commit-bottom-bar-staged-counter').className).toContain(
      'text-destructive',
    )
  })
})


describe('CommitBottomBar — the commit button explains itself', () => {
  beforeEach(() => {
    mockUseSuggest.mockReturnValue(makeState())
  })

  it('an empty message: the title and the hint both say so', () => {
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-commit')).toHaveAttribute(
      'title', 'Commit message is empty',
    )
    expect(
      screen.getByText('The message is empty — type one, or generate it.'),
    ).toBeInTheDocument()
  })

  it('no empty hint while a draft is generating', () => {
    mockUseSuggest.mockReturnValue(makeState({ isPending: true }))
    render(<CommitBottomBar taskId="task-1" />)
    expect(screen.queryByText('The message is empty — type one, or generate it.')).toBeNull()
    expect(screen.getByTestId('commit-bottom-bar-textarea')).toHaveAttribute(
      'placeholder', 'Generating a commit message…',
    )
  })

  it('a partial selection names the count; no selection context names the whole tree', () => {
    const { rerender } = render(
      <CommitBottomBar taskId="task-1" stagedCount={2} stageableCount={5} />,
    )
    typeMessage('feat: x')
    expect(screen.getByTestId('commit-bottom-bar-commit')).toHaveAttribute(
      'title', 'Commit 2 of 5 changed files',
    )
    rerender(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-commit')).toHaveAttribute(
      'title', 'Stage and commit every changed file',
    )
  })

  it('a pending generation and a pending commit each name themselves', () => {
    const { rerender } = render(<CommitBottomBar taskId="task-1" />)
    typeMessage('feat: x')
    mockUseSuggest.mockReturnValue(makeState({ isPending: true }))
    rerender(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-commit')).toHaveAttribute(
      'title', 'Wait for the draft to finish generating',
    )
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(makeCommitState({ isPending: true }))
    rerender(<CommitBottomBar taskId="task-1" />)
    expect(screen.getByTestId('commit-bottom-bar-commit')).toHaveAttribute(
      'title', 'Commit in flight',
    )
    expect(screen.getByTestId('commit-bottom-bar-generate')).toBeDisabled()
    expect(screen.getByTestId('commit-bottom-bar-textarea')).toHaveAttribute(
      'placeholder', 'Committing…',
    )
  })
})


describe('CommitBottomBar — status tones', () => {
  it.each([
    ['generating', makeState({ isPending: true }), makeCommitState(), 'Generating…', 'text-amber-700'],
    ['committing', makeState(), makeCommitState({ isPending: true }), 'Committing…', 'text-amber-700'],
    ['suggest error', makeState({ isError: true, error: new Error('x') }), makeCommitState(), 'Error', 'text-destructive'],
    ['commit error', makeState(), makeCommitState({ isError: true, error: new Error('x') }), 'Error', 'text-destructive'],
    ['committed', makeState(), committed(), 'Committed', 'text-emerald-700'],
    ['draft ready', makeState({ isSuccess: true, data: { commit_message: 'm' } }), makeCommitState(), 'Draft ready', 'text-emerald-700'],
    ['idle', makeState(), makeCommitState(), 'No message yet', 'text-muted-foreground'],
  ])('%s', (_name, suggest, commit, label, tone) => {
    mockUseSuggest.mockReturnValue(suggest)
    mockUseCommit.mockReturnValue(commit)
    render(<CommitBottomBar taskId="task-1" />)
    const pill = screen.getByTestId('commit-bottom-bar-status')
    expect(pill).toHaveTextContent(label)
    expect(pill.className).toContain(tone)
  })
})


describe('CommitBottomBar — push status after a refusal, and the re-push', () => {
  beforeEach(() => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(committed())
  })

  it.each([
    ['confirmations_missing' as const, 'Needs your confirmation', 'text-amber-700'],
    ['policy_blocked' as const, 'Blocked by policy', 'text-destructive'],
  ])('a %s refusal names itself on the push pill', async (type, label, tone) => {
    const { PushPolicyViolationError } = await import('../api/use-tasks')
    mockUsePush.mockReturnValue(
      makePushState({
        isError: true,
        mutateAsync: vi.fn().mockRejectedValue(
          new PushPolicyViolationError({ type, reasons: ['protected_branch'], message: 'm' }),
        ),
      }),
    )
    render(<CommitBottomBar taskId="task-1" branch="main" />)
    const pill = screen.getByTestId('commit-bottom-bar-push-status')
    expect(pill).toHaveTextContent('Error')
    fireEvent.click(screen.getByTestId('commit-bottom-bar-push'))
    await waitFor(() => expect(pill).toHaveTextContent(label))
    expect(pill.className).toContain(tone)
  })

  it('confirming the reasons re-sends the push with them, and success closes the modal', async () => {
    const { PushPolicyViolationError } = await import('../api/use-tasks')
    const mutateAsync = vi.fn()
      .mockRejectedValueOnce(
        new PushPolicyViolationError({
          type: 'confirmations_missing', reasons: ['protected_branch'], message: 'm',
        }),
      )
      .mockResolvedValueOnce({ pushed_sha: 'f'.repeat(40), remote_ref: 'refs/heads/main' })
    mockUsePush.mockReturnValue(makePushState({ mutateAsync }))
    render(<CommitBottomBar taskId="task-1" branch="main" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-push'))
    await waitFor(() => {
      expect(document.body.querySelector('[data-testid="push-policy-modal"]')).not.toBeNull()
    })
    fireEvent.click(screen.getByTestId('push-policy-reason-toggle-protected_branch'))
    fireEvent.click(screen.getByTestId('push-policy-modal-transmit'))
    await waitFor(() => {
      expect(document.body.querySelector('[data-testid="push-policy-modal"]')).toBeNull()
    })
    expect(mutateAsync).toHaveBeenLastCalledWith({
      task_id: 'task-1',
      body: { branch: 'main', force_push: false, confirmed_reasons: ['protected_branch'] },
    })
  })

  it('a push after an opened MR retires the stale MR link', async () => {
    mockUsePush.mockReturnValue(
      makePushState({
        isSuccess: true,
        data: { pushed_sha: 'a'.repeat(40), remote_ref: 'refs/heads/feat-foo' },
      }),
    )
    render(<CommitBottomBar taskId="task-1" branch="feat-foo" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-create-mr'))
    fireEvent.click(screen.getByTestId('create-mr-dialog-submit'))
    await waitFor(() => {
      expect(screen.getByTestId('commit-bottom-bar-mr-link')).toHaveTextContent(
        'View merge request #42',
      )
    })
    fireEvent.click(screen.getByTestId('commit-bottom-bar-push'))
    await waitFor(() => {
      expect(screen.queryByTestId('commit-bottom-bar-mr-link')).toBeNull()
    })
    expect(screen.getByTestId('commit-bottom-bar-create-mr')).toBeInTheDocument()
  })

  it('an MR without a number is labelled by its provider id', async () => {
    mockUsePush.mockReturnValue(
      makePushState({
        isSuccess: true,
        data: { pushed_sha: 'a'.repeat(40), remote_ref: 'refs/heads/feat-foo' },
      }),
    )
    mockUseCreateMr.mockReturnValue(
      makeCreateMrState({
        mutateAsync: vi.fn().mockResolvedValue({
          provider_mr_id: 'PR-7', number: 0, web_url: 'https://x/pr/7',
          mr_state: 'open', source_branch: 'feat-foo', target_branch: 'main',
        }),
      }),
    )
    render(<CommitBottomBar taskId="task-1" branch="feat-foo" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-create-mr'))
    fireEvent.click(screen.getByTestId('create-mr-dialog-submit'))
    await waitFor(() => {
      expect(screen.getByTestId('commit-bottom-bar-mr-link')).toHaveTextContent(
        'View merge request PR-7',
      )
    })
    expect(vi.mocked(toast.success)).toHaveBeenCalledWith('Opened MR PR-7 → main')
    await waitFor(() => {
      expect(document.body.querySelector('[data-testid="create-mr-dialog"]')).toBeNull()
    })
    expect(screen.getByTestId('commit-bottom-bar-mr-link')).toHaveAttribute('href', 'https://x/pr/7')
  })

  it('the MR dialog stays open while the MR is being opened', () => {
    mockUsePush.mockReturnValue(
      makePushState({
        isSuccess: true,
        data: { pushed_sha: 'a'.repeat(40), remote_ref: 'refs/heads/feat-foo' },
      }),
    )
    const { rerender } = render(<CommitBottomBar taskId="task-1" branch="feat-foo" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-create-mr'))
    mockUseCreateMr.mockReturnValue(makeCreateMrState({ isPending: true }))
    rerender(<CommitBottomBar taskId="task-1" branch="feat-foo" />)
    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
    expect(document.body.querySelector('[data-testid="create-mr-dialog"]')).not.toBeNull()
    expect(screen.getByTestId('commit-bottom-bar-create-mr')).toHaveTextContent('Opening…')
  })

  it('the push tooltip names a re-push, and a push of the just-landed commit', () => {
    const { rerender } = render(<CommitBottomBar taskId="task-1" branch="main" />)
    expect(screen.getByTestId('commit-bottom-bar-push')).toHaveAttribute(
      'title', 'Push the just-landed commit to the remote',
    )
    mockUsePush.mockReturnValue(
      makePushState({ isSuccess: true, data: { pushed_sha: 'a'.repeat(40), remote_ref: 'r' } }),
    )
    rerender(<CommitBottomBar taskId="task-1" branch="main" />)
    expect(screen.getByTestId('commit-bottom-bar-push')).toHaveAttribute(
      'title', 'Re-push (e.g. after additional commits)',
    )
    expect(screen.getByTestId('commit-bottom-bar-push-status').className).toContain('text-sky-700')
  })

  it('the forge gate opens the connect dialog for its project', () => {
    render(
      <CommitBottomBar taskId="task-1" branch="main" forgeLinked={false} projectId="p-9" />,
    )
    expect(screen.queryByTestId('connect-forge-dialog-stub')).toBeNull()
    fireEvent.click(screen.getByTestId('commit-bottom-bar-connect-forge'))
    expect(screen.getByTestId('connect-forge-dialog-stub')).toHaveTextContent('p-9')
  })
})


describe('CommitBottomBar — hiding the bar keeps what it holds', () => {
  it('the typed message, the push result and the MR link survive Hide → Show', async () => {
    mockUseSuggest.mockReturnValue(makeState())
    mockUseCommit.mockReturnValue(committed())
    mockUsePush.mockReturnValue(
      makePushState({
        isSuccess: true,
        data: { pushed_sha: 'a'.repeat(40), remote_ref: 'refs/heads/feat-foo' },
      }),
    )
    render(<CommitBottomBar taskId="task-1" branch="feat-foo" />)
    fireEvent.click(screen.getByTestId('commit-bottom-bar-create-mr'))
    fireEvent.click(screen.getByTestId('create-mr-dialog-submit'))
    await waitFor(() => {
      expect(screen.getByTestId('commit-bottom-bar-mr-link')).toBeInTheDocument()
    })
    typeMessage('feat: half-typed')
    fireEvent.click(screen.getByTestId('commit-bottom-bar-collapse'))
    fireEvent.click(screen.getByTestId('commit-bottom-bar-collapsed'))
    expect(screen.getByTestId('commit-bottom-bar-textarea')).toHaveValue('feat: half-typed')
    expect(screen.getByTestId('commit-bottom-bar-mr-link')).toHaveTextContent('#42')
  })
})
