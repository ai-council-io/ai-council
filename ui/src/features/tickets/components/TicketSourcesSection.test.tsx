import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { AxiosError, AxiosHeaders } from 'axios'
import { TicketSourcesSection } from './TicketSourcesSection'
import type { ProjectTicketSource } from '../api/use-ticket-sources'

const mockUseSources = vi.fn()
const mockUseAdd = vi.fn()
const mockUseResolve = vi.fn()
const mockUseToggle = vi.fn()
const mockUseImportSince = vi.fn()
const mockUseDelete = vi.fn()
const mockUseIngestRuns = vi.fn()
const mockUseCredentials = vi.fn()

vi.mock('../api/use-ticket-sources', () => ({
  useProjectTicketSources: () => mockUseSources(),
  useAddTicketSource: () => mockUseAdd(),
  useResolveTicketSource: () => mockUseResolve(),
  useSetTicketSourceEnabled: () => mockUseToggle(),
  useSetTicketSourceImportSince: () => mockUseImportSince(),
  useDeleteTicketSource: () => mockUseDelete(),
  useTicketIngestRuns: () => mockUseIngestRuns(),
}))

vi.mock('../api/use-ticket-credentials', () => ({
  useTicketCredentials: (provider: string) => mockUseCredentials(provider),
}))

// The trackers the server says this installation reads (ADR-230); every one unless a test says.
const named = vi.hoisted(() => ({ keys: ['redmine', 'github', 'jira'] as string[] }))
vi.mock('../api/use-ticket-providers', async (importActual) => {
  const actual = await importActual<typeof import('../api/use-ticket-providers')>()
  return {
    ...actual,
    useTicketProviders: () => ({ data: named.keys, isPending: false, isError: false }),
    useNamedTrackers: () => actual.namedTrackers(named.keys),
  }
})

const mockUsePermissions = vi.fn()
const mockUseProject = vi.fn()

vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => mockUsePermissions(),
}))

vi.mock('@/features/projects/api/use-project', () => ({
  useProject: () => mockUseProject(),
}))

vi.mock('react-router', () => ({ Link: ({ children }: { children: unknown }) => <>{children}</> }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

function src(over: Partial<ProjectTicketSource> = {}): ProjectTicketSource {
  return {
    id: 'src-1',
    project_id: 'proj-1',
    provider: 'redmine',
    base_url: 'https://redmine.example.com',
    project_identifier: 'my-redmine',
    owner_id: 'owner-1',
    enabled: true,
    last_poll_status: 'OK',
    last_poll_error: '',
    last_polled_at: 1_752_900_000,
    // Every binding carries one, `{}` when nothing is classified (ADR-112) — the
    // server always sends the key, so a fixture that omitted it would be describing
    // a payload that does not exist.
    status_mapping: {},
    // ADR-174: every binding the server lists carries its horizon and its counts.
    import_since: null,
    records_total: null,
    records_distilled: null,
    records_pending: null,
    // ADR-173: null where not counted, or before a poll named the reading it used.
    records_to_reread: null,
    ...over,
  }
}

function setup(
  opts: {
    data?: ProjectTicketSource[]
    error?: unknown
    pending?: boolean
    canEdit?: boolean
    isOwner?: boolean
  } = {},
) {
  const success = !opts.error && !opts.pending
  mockUseSources.mockReturnValue({
    data: success ? { sources: opts.data ?? [] } : undefined,
    error: opts.error,
    isPending: opts.pending ?? false,
    isError: Boolean(opts.error),
    isSuccess: success,
  })
  mockUseAdd.mockReturnValue({ mutateAsync: vi.fn(), isPending: false })
  mockUseResolve.mockReturnValue({ mutateAsync: vi.fn(), isPending: false })
  mockUseToggle.mockReturnValue({ mutate: vi.fn(), isPending: false })
  mockUseImportSince.mockReturnValue({ mutateAsync: vi.fn(), isPending: false })
  mockUseDelete.mockReturnValue({ mutateAsync: vi.fn(), isPending: false })
  mockUseIngestRuns.mockReturnValue({ data: { runs: [] }, isLoading: false })
  // Both trackers keyed by default: Redmine on the caller's own server, GitHub.com.
  mockUseCredentials.mockImplementation((provider: string) => ({
    data: {
      configured: true,
      has_key: true,
      base_url: provider === 'github' ? 'https://api.github.com' : 'https://tracker.example.net',
    },
  }))
  mockUsePermissions.mockReturnValue({
    can: vi.fn(() => opts.canEdit ?? true),
    data: { user_id: 'user-1' },
  })
  mockUseProject.mockReturnValue({
    data: { owner_id: opts.isOwner ? 'user-1' : 'someone-else' },
  })
}

describe('TicketSourcesSection', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    named.keys = ['redmine', 'github', 'jira']
  })

  it('lists bound sources with their tracker and a poll status', () => {
    setup({ data: [src({ project_identifier: 'billing-core' })] })
    render(<TicketSourcesSection projectId="proj-1" />)
    expect(screen.getByText('billing-core')).toBeInTheDocument()
    expect(screen.getByText('Redmine')).toBeInTheDocument()
    expect(screen.getByText('Synced')).toBeInTheDocument()
  })

  it('shows an empty state when nothing is bound', () => {
    setup({ data: [] })
    render(<TicketSourcesSection projectId="proj-1" />)
    expect(screen.getByText(/no ticket source bound yet/i)).toBeInTheDocument()
  })

  it('explains the permission gate on 403 instead of vanishing', () => {
    setup({ error: { response: { status: 403 } } })
    render(<TicketSourcesSection projectId="proj-1" />)
    expect(
      screen.getByText(/don't have permission to view this project's ticket sources/i),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /bind source/i })).not.toBeInTheDocument()
  })

  it('renders a read-only list for a viewer without the edit grant', () => {
    setup({ data: [src({ project_identifier: 'billing-core' })], canEdit: false })
    render(<TicketSourcesSection projectId="proj-1" />)
    expect(screen.getByText('billing-core')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /journal/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /bind source/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /pause|resume/i })).not.toBeInTheDocument()
  })

  it('shows management controls to the project owner even without a grant', () => {
    setup({ data: [src()], canEdit: false, isOwner: true })
    render(<TicketSourcesSection projectId="proj-1" />)
    expect(screen.getByRole('button', { name: /bind source/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /pause/i })).toBeInTheDocument()
  })

  it('prefers the 403 note over stale data when a refetch loses access', () => {
    // v5 keeps `data` from the last success while `error` reflects the failed
    // refetch — the gate note must win over the stale management list.
    setup()
    mockUseSources.mockReturnValue({
      data: { sources: [src({ project_identifier: 'billing-core' })] },
      error: { response: { status: 403 } },
      isPending: false,
      isError: true,
      isSuccess: false,
    })
    render(<TicketSourcesSection projectId="proj-1" />)
    expect(
      screen.getByText(/don't have permission to view this project's ticket sources/i),
    ).toBeInTheDocument()
    expect(screen.queryByText('billing-core')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /bind source/i })).not.toBeInTheDocument()
  })

  it('shows a loading state while the sources are being fetched', () => {
    setup({ pending: true })
    render(<TicketSourcesSection projectId="proj-1" />)
    expect(screen.getByText(/loading ticket sources/i)).toBeInTheDocument()
    expect(screen.queryByText(/no ticket source bound yet/i)).not.toBeInTheDocument()
  })

  it('surfaces a non-403 load failure with the server detail', () => {
    setup({
      error: { response: { status: 503, data: { detail: 'state-service unavailable' } } },
    })
    render(<TicketSourcesSection projectId="proj-1" />)
    expect(screen.getByText(/could not load ticket sources/i)).toBeInTheDocument()
    expect(screen.getByText(/state-service unavailable/i)).toBeInTheDocument()
  })

  // An open build reads GitHub issues only (ADR-230): Jira and Redmine are not offered there,
  // and a build that reads all three offers all three (the control).
  it.each([
    [['github'], ['GitHub'], ['Jira', 'Redmine']],
    [['redmine', 'github', 'jira'], ['Redmine', 'GitHub', 'Jira'], []],
  ])('the dialog offers the trackers the server names: %j', (keys, shown, hidden) => {
    named.keys = keys
    setup({ data: [] })
    render(<TicketSourcesSection projectId="proj-1" />)
    fireEvent.click(screen.getByRole('button', { name: /bind source/i }))
    const dialog = screen.getByRole('dialog')
    for (const name of shown) {
      expect(within(dialog).getByRole('button', { name: new RegExp(name, 'i') })).toBeInTheDocument()
    }
    for (const name of hidden) {
      expect(within(dialog).queryByRole('button', { name: new RegExp(name, 'i') })).toBeNull()
    }
  })

  it('the empty state invites binding only the trackers the server names', () => {
    named.keys = ['github']
    setup({ data: [] })
    render(<TicketSourcesSection projectId="proj-1" />)
    expect(screen.getByText(/no ticket source bound yet/i)).toHaveTextContent(
      'No ticket source bound yet. Bind a GitHub repository to start syncing tickets.',
    )
  })

  it('opens the bind dialog on Bind source', () => {
    setup({ data: [] })
    render(<TicketSourcesSection projectId="proj-1" />)
    fireEvent.click(screen.getByRole('button', { name: /bind source/i }))
    expect(screen.getByText('Bind a ticket source')).toBeInTheDocument()
  })

  it('binds by ONE pasted link, checked first, with the horizon the person chose', async () => {
    // 2026-09-18: two free-text fields let a person put the project PAGE in the URL
    // field and the display NAME in the identifier field; every poll then 404'd.
    setup({ data: [] })
    const resolveAsync = vi.fn().mockResolvedValue({
      base_url: 'https://api.github.com',
      project_identifier: 'keycloak/keycloak',
      counts: [
        { since: 1, tickets: 1178 },
        { since: 2, tickets: 2523 },
        { since: 3, tickets: null },
        { since: 4, tickets: null },
        { since: null, tickets: 20545 },
      ],
    })
    mockUseResolve.mockReturnValue({ mutateAsync: resolveAsync, isPending: false })
    const addAsync = vi.fn().mockResolvedValue(
      src({ provider: 'github', project_identifier: 'keycloak/keycloak', import_since: 1 }),
    )
    mockUseAdd.mockReturnValue({ mutateAsync: addAsync, isPending: false })
    render(<TicketSourcesSection projectId="proj-1" />)
    fireEvent.click(screen.getByRole('button', { name: /bind source/i }))
    const dialog = screen.getByRole('dialog')

    fireEvent.click(within(dialog).getByRole('button', { name: /github/i }))
    expect(within(dialog).getAllByRole('textbox')).toHaveLength(1)
    fireEvent.change(within(dialog).getByRole('textbox'), {
      target: { value: '  https://github.com/keycloak/keycloak/issues ' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: /check/i }))

    await waitFor(() => expect(resolveAsync).toHaveBeenCalledTimes(1))
    const asked = resolveAsync.mock.calls[0][0]
    expect(asked.provider).toBe('github')
    expect(asked.project_url).toBe('https://github.com/keycloak/keycloak/issues')
    // Five horizons, the whole history last and unset.
    expect(asked.since).toHaveLength(5)
    expect(asked.since[4]).toBeNull()

    // Counts as the tracker gave them; the ones it could not give are a dash, never 0.
    const horizons = await within(dialog).findByRole('radiogroup')
    expect(within(horizons).getByText('1,178 tickets')).toBeInTheDocument()
    expect(within(horizons).getAllByText('—')).toHaveLength(2)
    // Over the default budget everywhere: the narrowest is offered.
    expect(within(horizons).getByRole('radio', { name: /last month/i })).toHaveAttribute('aria-checked', 'true')

    fireEvent.click(within(horizons).getByRole('radio', { name: /last 3 months/i }))
    fireEvent.click(within(dialog).getByRole('button', { name: /bind source/i }))
    await waitFor(() => expect(addAsync).toHaveBeenCalledTimes(1))
    expect(addAsync.mock.calls[0][0]).toEqual({
      provider: 'github',
      project_url: 'https://github.com/keycloak/keycloak/issues',
      import_since: asked.since[1],
    })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('shows why a link was refused inside the dialog and keeps what was pasted', async () => {
    setup({ data: [] })
    const refusal = 'This is a link to issue #10857, not to a project.'
    const resolveAsync = vi.fn().mockRejectedValue(
      new AxiosError('Request failed with status code 400', 'ERR_BAD_REQUEST', undefined, undefined, {
        status: 400,
        statusText: 'Bad Request',
        headers: {},
        config: { headers: new AxiosHeaders() },
        data: { detail: refusal },
      }),
    )
    mockUseResolve.mockReturnValue({ mutateAsync: resolveAsync, isPending: false })
    render(<TicketSourcesSection projectId="proj-1" />)
    fireEvent.click(screen.getByRole('button', { name: /bind source/i }))

    const dialog = screen.getByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /redmine/i }))
    const field = within(dialog).getByRole('textbox')
    fireEvent.change(field, { target: { value: 'https://tracker.example.net/issues/10857' } })
    fireEvent.click(within(dialog).getByRole('button', { name: /check/i }))

    expect(await within(dialog).findByText(refusal)).toBeInTheDocument()
    expect(field).toHaveValue('https://tracker.example.net/issues/10857')
    expect(within(dialog).queryByRole('radiogroup')).not.toBeInTheDocument()
  })

  it('shows why the project cannot hold a binding, next to the Bind button', async () => {
    setup({ data: [] })
    mockUseResolve.mockReturnValue({
      mutateAsync: vi.fn().mockResolvedValue({
        base_url: 'https://api.github.com',
        project_identifier: 'keycloak/keycloak',
        counts: [1, 2, 3, 4, 5].map((n) => ({ since: n, tickets: 10 })),
      }),
      isPending: false,
    })
    const reason =
      "this project already reads Redmine tickets ('northwind-dwh' at https://tracker.example.net), and a project finds its tickets by number"
    mockUseAdd.mockReturnValue({
      mutateAsync: vi.fn().mockRejectedValue(
        new AxiosError('Request failed with status code 409', 'ERR_BAD_REQUEST', undefined, undefined, {
          status: 409,
          statusText: 'Conflict',
          headers: {},
          config: { headers: new AxiosHeaders() },
          data: { detail: reason },
        }),
      ),
      isPending: false,
    })
    render(<TicketSourcesSection projectId="proj-1" />)
    fireEvent.click(screen.getByRole('button', { name: /bind source/i }))
    const dialog = screen.getByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /github/i }))
    fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: 'keycloak/keycloak' } })
    fireEvent.click(within(dialog).getByRole('button', { name: /check/i }))
    await within(dialog).findByRole('radiogroup')
    fireEvent.click(within(dialog).getByRole('button', { name: /bind source/i }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(reason)
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('offers a tracker without its credential but will not bind from it, and says where it goes', () => {
    setup({ data: [] })
    mockUseCredentials.mockImplementation((provider: string) => ({
      data: provider === 'github'
        ? { configured: false, has_key: false, base_url: '' }
        : { configured: true, has_key: true, base_url: 'https://tracker.example.net' },
    }))
    render(<TicketSourcesSection projectId="proj-1" />)
    fireEvent.click(screen.getByRole('button', { name: /bind source/i }))
    const dialog = screen.getByRole('dialog')
    const github = within(dialog).getByRole('button', { name: /github/i })
    expect(github).toBeDisabled()
    expect(within(github).getByText(/add one in settings/i)).toBeInTheDocument()
    // GitHub's word for it (2026-09-28: "no key yet" on GitHub's row sent the reader to the
    // App page's client secrets).
    expect(github).toHaveTextContent(/no token yet/i)
    expect(github.textContent).not.toMatch(/\bkey\b/i)
    // The dialog binds from either tracker, so it names neither one's word.
    expect(within(dialog).getByText(/under your own credentials/i)).toBeInTheDocument()
  })

  it('suggests the shape of a link on the caller’s own Redmine', () => {
    setup({ data: [] })
    mockUseCredentials.mockImplementation(() => ({
      data: { configured: true, has_key: true, base_url: 'https://tracker.example.net/' },
    }))
    render(<TicketSourcesSection projectId="proj-1" />)
    fireEvent.click(screen.getByRole('button', { name: /bind source/i }))
    const dialog = screen.getByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /redmine/i }))
    expect(within(dialog).getByRole('textbox')).toHaveAttribute(
      'placeholder',
      'https://tracker.example.net/projects/my-project',
    )
  })

  it('shows how far back a binding imports and how far the import has got', () => {
    setup({
      data: [src({
        provider: 'github',
        project_identifier: 'keycloak/keycloak',
        import_since: Date.parse('2026-06-28T00:00:00Z') / 1000,
        records_total: 2523,
        records_distilled: 312,
        records_pending: 2211,
      })],
    })
    render(<TicketSourcesSection projectId="proj-1" />)
    expect(screen.getByText(/imports since .*2026/i)).toHaveTextContent(
      /2,523 synced · 312 distilled · 2,211 waiting/,
    )
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '312')
  })

  it('says how many synced tickets wait to be read again by a newer reading of the tracker', () => {
    setup({
      data: [src({
        provider: 'github',
        project_identifier: 'keycloak/keycloak',
        records_total: 1198,
        records_distilled: 265,
        records_pending: 933,
        records_to_reread: 1098,
      })],
    })
    render(<TicketSourcesSection projectId="proj-1" />)
    const reread = screen.getByText(/1,098 to read again/)
    expect(reread).toHaveAttribute('title', expect.stringMatching(/newer reading/i))
  })

  it('says nothing about reading again when nothing waits or nothing was counted', () => {
    setup({
      data: [
        src({ id: 'a', records_total: 4, records_distilled: 4, records_pending: 0, records_to_reread: 0 }),
        src({ id: 'b', project_identifier: 'other', records_total: 2, records_distilled: 2, records_pending: 0 }),
      ],
    })
    render(<TicketSourcesSection projectId="proj-1" />)
    expect(screen.queryByText(/to read again/)).not.toBeInTheDocument()
  })

  it('reads a binding with no horizon as the whole history, and an uncounted one without numbers', () => {
    setup({ data: [src()] })
    render(<TicketSourcesSection projectId="proj-1" />)
    expect(screen.getByText('Imports the whole history')).toBeInTheDocument()
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
  })

  it('moves the horizon and says that earlier history arrives over the next sweeps', async () => {
    const { toast } = await import('sonner')
    setup({ data: [src({ import_since: Date.parse('2026-08-28T00:00:00Z') / 1000 })] })
    const moveAsync = vi.fn().mockResolvedValue(src({ import_since: null }))
    mockUseImportSince.mockReturnValue({ mutateAsync: moveAsync, isPending: false })
    render(<TicketSourcesSection projectId="proj-1" />)
    fireEvent.click(screen.getByRole('button', { name: /horizon/i }))
    fireEvent.click(screen.getByRole('radio', { name: /whole history/i }))
    expect(screen.getByText(/earlier than now/i)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /save horizon/i }))
    await waitFor(() =>
      expect(moveAsync).toHaveBeenCalledWith({ sourceId: 'src-1', import_since: null }),
    )
    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith(expect.stringMatching(/arrive over the next sweeps/)),
    )
  })

  it('does not offer the horizon to a viewer', () => {
    setup({ data: [src()], canEdit: false })
    render(<TicketSourcesSection projectId="proj-1" />)
    expect(screen.queryByRole('button', { name: /horizon/i })).not.toBeInTheDocument()
  })

  it('expands the ingest journal on Journal', () => {
    setup({ data: [src()] })
    mockUseIngestRuns.mockReturnValue({
      data: {
        runs: [
          { id: 'r1', external_id: '42', ticket_subject: 'Broken increment', status: 'distilled',
            entries_written: 3, error: '', started_at: 1000, finished_at: 2000 },
        ],
      },
      isLoading: false,
    })
    render(<TicketSourcesSection projectId="proj-1" />)
    fireEvent.click(screen.getByRole('button', { name: /journal/i }))
    expect(screen.getByText(/broken increment/i)).toBeInTheDocument()
    expect(screen.getByText('3 entries')).toBeInTheDocument()
  })
})

describe('TicketSourcesSection · self-correction marker', () => {
  beforeEach(() => vi.clearAllMocks())

  function withRuns(runs: Record<string, unknown>[]) {
    setup({ data: [src()] })
    mockUseIngestRuns.mockReturnValue({ data: { runs }, isLoading: false })
    render(<TicketSourcesSection projectId="proj-1" />)
    fireEvent.click(screen.getByRole('button', { name: /journal/i }))
  }

  const base = {
    id: 'r1', external_id: '42', ticket_subject: 'Broken increment',
    status: 'distilled', entries_written: 3, error: '',
    started_at: 1000, finished_at: 2000,
  }

  it('marks a run whose first answer had to be corrected', () => {
    withRuns([{ ...base, corrected: true, attempts: 2 }])
    expect(screen.getByText('corrected')).toBeInTheDocument()
  })

  it('says nothing on a run that needed no correction', () => {
    withRuns([{ ...base, corrected: false, attempts: 1 }])
    expect(screen.queryByText('corrected')).not.toBeInTheDocument()
  })

  it('names an unmeasured run as unmeasured rather than as healthy', () => {
    // `null` is the state of every run written before the field existed. Rendering it as a
    // clean row would claim a correction was considered and not needed — a fact nobody
    // measured. The footnote is what keeps the absence legible.
    withRuns([{ ...base, corrected: null, attempts: null }])
    expect(screen.queryByText('corrected')).not.toBeInTheDocument()
    expect(screen.getByText(/predate answer-quality measurement/)).toBeInTheDocument()
  })

  it('counts only the unmeasured rows in the footnote', () => {
    withRuns([
      { ...base, id: 'a', corrected: true, attempts: 2 },
      { ...base, id: 'b', corrected: false, attempts: 1 },
      { ...base, id: 'c', corrected: null, attempts: null },
    ])
    expect(screen.getByText(/^1 of these runs predate/)).toBeInTheDocument()
  })

  it('keeps the cost in the tooltip rather than the label', () => {
    // A count reads 2 whether the correction worked or not, so it must not be the headline.
    withRuns([{ ...base, corrected: true, attempts: 2 }])
    expect(screen.getByText('corrected').getAttribute('title')).toContain('2 passes')
  })
})
