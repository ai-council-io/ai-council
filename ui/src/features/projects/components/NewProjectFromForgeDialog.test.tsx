import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { AxiosError, AxiosHeaders } from 'axios'
import { NewProjectFromForgeDialog } from './NewProjectFromForgeDialog'
import type {
  ForgeConnection,
  ForgeRepo,
  ForgeBranch,
} from '@/types/api'

// Mock the hook modules the dialog imports.  We avoid spinning a real
// QueryClient so each test sets canned hook return values directly.
const mockUseForgeConnections = vi.fn()
const mockUseForgeRepos = vi.fn()
const mockUseForgeBranches = vi.fn()
const mockResolveRepo = vi.fn()

vi.mock('@/features/settings/forges/api/use-forges', () => ({
  useForgeConnections: (...args: unknown[]) => mockUseForgeConnections(...args),
}))

vi.mock('../api/use-forge-repos', () => ({
  useForgeRepos: (...args: unknown[]) => mockUseForgeRepos(...args),
  useForgeBranches: (...args: unknown[]) => mockUseForgeBranches(...args),
  useResolveForgeRepo: () => ({ mutateAsync: mockResolveRepo, isPending: false }),
}))

function wrap(ui: React.ReactElement) {
  return render(<MemoryRouter>{ui}</MemoryRouter>)
}

const gitlabConn: ForgeConnection = {
  provider: 'gitlab',
  installation_id: '',
  repos_count: 0,
  scopes: ['read_api'],
  connected_at: 1_700_000_000,
  auth_method: '',
  account_username: '',
  token_login: '',
}

const githubConn: ForgeConnection = {
  provider: 'github',
  installation_id: '111',
  repos_count: 2,
  scopes: [],
  connected_at: 1_700_000_000,
  auth_method: '',
  account_username: '',
  token_login: '',
}

const alphaRepo: ForgeRepo = {
  provider_repo_id: '42',
  full_name: 'acme/alpha',
  canonical_url: 'https://gitlab.example/acme/alpha.git',
  default_branch: 'main',
  private: true,
  description: 'The alpha service',
  writable: true,
}

const betaRepo: ForgeRepo = {
  provider_repo_id: '43',
  full_name: 'acme/beta',
  canonical_url: 'https://gitlab.example/acme/beta.git',
  default_branch: 'develop',
  private: false,
  description: '',
  writable: null,
}

// A public repository no installation of ours covers — named by a link (ADR-172). An App
// installation token is not told its permissions on it, so the forge says nothing: null.
const keycloakRepo: ForgeRepo = {
  provider_repo_id: 'keycloak/keycloak',
  full_name: 'keycloak/keycloak',
  canonical_url: 'https://github.com/keycloak/keycloak.git',
  default_branch: 'main',
  private: false,
  description: 'Open Source Identity and Access Management',
  writable: null,
}

const mainBranch: ForgeBranch = { name: 'main', head_sha: 'abc1234567', protected: true }
const featureBranch: ForgeBranch = { name: 'feature/x', head_sha: 'def4567890', protected: false }

function setConnections(connections: ForgeConnection[]) {
  mockUseForgeConnections.mockReturnValue({
    data: { connections },
    isLoading: false,
    isError: false,
    refetch: vi.fn(),
  })
}

function setRepos(repos: ForgeRepo[], { isLoading = false, isError = false } = {}) {
  mockUseForgeRepos.mockReturnValue({
    data: { repos },
    isLoading,
    isError,
  })
}

function setBranches(branches: ForgeBranch[], { isLoading = false, isError = false } = {}) {
  mockUseForgeBranches.mockReturnValue({
    data: { branches },
    isLoading,
    isError,
  })
}

describe('NewProjectFromForgeDialog', () => {
  beforeEach(() => {
    mockUseForgeConnections.mockReset()
    mockUseForgeRepos.mockReset()
    mockUseForgeBranches.mockReset()
    mockResolveRepo.mockReset()
  })

  it('shows empty state when no forges connected', () => {
    setConnections([])
    setRepos([])
    setBranches([])
    wrap(
      <NewProjectFromForgeDialog
        open
        onOpenChange={vi.fn()}
        onSelect={vi.fn()}
      />,
    )
    expect(screen.getByText(/no forges connected/i)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /open settings/i })).toBeInTheDocument()
  })

  it('renders provider choices from connections (github → per-install)', () => {
    setConnections([gitlabConn, githubConn])
    setRepos([])
    setBranches([])
    wrap(
      <NewProjectFromForgeDialog open onOpenChange={vi.fn()} onSelect={vi.fn()} />,
    )
    expect(screen.getByText('gitlab').closest('button')).toBeInTheDocument()
    expect(
      screen.getByText(/github · install 111/).closest('button'),
    ).toBeInTheDocument()
  })

  it('renders repo list after provider selection with monospace full_name', async () => {
    setConnections([gitlabConn])
    setRepos([alphaRepo, betaRepo])
    setBranches([])
    wrap(<NewProjectFromForgeDialog open onOpenChange={vi.fn()} onSelect={vi.fn()} />)

    fireEvent.click(screen.getByText('gitlab').closest('button') as HTMLButtonElement)
    await waitFor(() => {
      expect(screen.getByText('acme/alpha')).toBeInTheDocument()
    })
    expect(screen.getByText('acme/beta')).toBeInTheDocument()
    // Search input is autofocused and present.
    expect(screen.getByPlaceholderText('Search repositories, or paste a link…')).toBeInTheDocument()
  })

  it('filters repo list by search query', async () => {
    setConnections([gitlabConn])
    setRepos([alphaRepo, betaRepo])
    setBranches([])
    wrap(<NewProjectFromForgeDialog open onOpenChange={vi.fn()} onSelect={vi.fn()} />)
    fireEvent.click(screen.getByText('gitlab').closest('button') as HTMLButtonElement)
    await waitFor(() => expect(screen.getByText('acme/alpha')).toBeInTheDocument())
    fireEvent.change(screen.getByPlaceholderText('Search repositories, or paste a link…'), {
      target: { value: 'beta' },
    })
    expect(screen.queryByText('acme/alpha')).not.toBeInTheDocument()
    expect(screen.getByText('acme/beta')).toBeInTheDocument()
  })

  it('auto-preselects default branch after repo pick', async () => {
    setConnections([gitlabConn])
    setRepos([alphaRepo])
    setBranches([mainBranch, featureBranch])
    wrap(<NewProjectFromForgeDialog open onOpenChange={vi.fn()} onSelect={vi.fn()} />)

    fireEvent.click(screen.getByText('gitlab').closest('button') as HTMLButtonElement)
    await waitFor(() => expect(screen.getByText('acme/alpha')).toBeInTheDocument())
    fireEvent.click(screen.getByText('acme/alpha'))

    // After selection, 03 branch section becomes visible and "main" is the
    // auto-chosen default — surfaced both as a ledger summary and as a
    // selected list item.  A second occurrence appears in the staged
    // preview block once branch is set.
    await waitFor(() => {
      const summary = screen.getAllByText('main')
      expect(summary.length).toBeGreaterThan(0)
    })
  })

  it('fires onSelect with the full selection shape', async () => {
    const onSelect = vi.fn()
    setConnections([githubConn])
    setRepos([alphaRepo])
    setBranches([mainBranch])
    wrap(
      <NewProjectFromForgeDialog open onOpenChange={vi.fn()} onSelect={onSelect} />,
    )
    fireEvent.click(screen.getByText(/github · install 111/).closest('button') as HTMLButtonElement)
    await waitFor(() => expect(screen.getByText('acme/alpha')).toBeInTheDocument())
    fireEvent.click(screen.getByText('acme/alpha'))
    await waitFor(() => {
      // At least one "main" is visible — matches either list item or summary.
      expect(screen.getAllByText('main').length).toBeGreaterThan(0)
    })
    fireEvent.click(screen.getByRole('button', { name: /stage selection/i }))
    expect(onSelect).toHaveBeenCalledWith({
      provider: 'github',
      provider_repo_id: '42',
      full_name: 'acme/alpha',
      canonical_url: 'https://gitlab.example/acme/alpha.git',
      default_branch: 'main',
      selected_branch: 'main',
      installation_id: '111',
    })
  })

  it('"change" link on done sections resets downstream state', async () => {
    setConnections([gitlabConn])
    setRepos([alphaRepo, betaRepo])
    setBranches([mainBranch])
    wrap(
      <NewProjectFromForgeDialog open onOpenChange={vi.fn()} onSelect={vi.fn()} />,
    )
    fireEvent.click(screen.getByText('gitlab').closest('button') as HTMLButtonElement)
    await waitFor(() => expect(screen.getByText('acme/alpha')).toBeInTheDocument())
    fireEvent.click(screen.getByText('acme/alpha'))
    await waitFor(() => screen.getAllByText('main'))

    // The provider section now renders as "done" with a change link.
    const changeLinks = screen.getAllByText(/✎ change/)
    // Click the first (provider's).
    fireEvent.click(changeLinks[0])

    // Provider picker is visible again and repo/branch rows are cleared.
    expect(screen.getByText('gitlab').closest('button') as HTMLButtonElement).toBeInTheDocument()
    // Repo section is hidden (no summary line).
    expect(screen.queryByText('acme/alpha')).not.toBeInTheDocument()
  })

  it('shows repos empty-filter message when no match', async () => {
    setConnections([gitlabConn])
    setRepos([alphaRepo])
    setBranches([])
    wrap(
      <NewProjectFromForgeDialog open onOpenChange={vi.fn()} onSelect={vi.fn()} />,
    )
    fireEvent.click(screen.getByText('gitlab').closest('button') as HTMLButtonElement)
    await waitFor(() => expect(screen.getByText('acme/alpha')).toBeInTheDocument())
    fireEvent.change(screen.getByPlaceholderText('Search repositories, or paste a link…'), {
      target: { value: 'zzz-nothing' },
    })
    expect(
      screen.getByText(/no repos match the filter/i),
    ).toBeInTheDocument()
  })

  it('shows empty-installation message when repos API returns []', async () => {
    setConnections([githubConn])
    setRepos([])
    setBranches([])
    wrap(<NewProjectFromForgeDialog open onOpenChange={vi.fn()} onSelect={vi.fn()} />)
    fireEvent.click(screen.getByText(/github · install 111/).closest('button') as HTMLButtonElement)
    await waitFor(() => {
      expect(
        screen.getByText(/no repos visible to this installation/i),
      ).toBeInTheDocument()
    })
  })

  it('renders the staged preview block once branch is chosen', async () => {
    setConnections([gitlabConn])
    setRepos([alphaRepo])
    setBranches([mainBranch])
    wrap(<NewProjectFromForgeDialog open onOpenChange={vi.fn()} onSelect={vi.fn()} />)
    fireEvent.click(screen.getByText('gitlab').closest('button') as HTMLButtonElement)
    await waitFor(() => expect(screen.getByText('acme/alpha')).toBeInTheDocument())
    fireEvent.click(screen.getByText('acme/alpha'))
    await waitFor(() => screen.getAllByText('main'))

    const staged = screen.getByText(/staged/i)
    expect(staged).toBeInTheDocument()
    // The preview `<pre>` contains a structured terraform-ish block.
    const preview = staged.parentElement
    expect(preview).toBeTruthy()
    expect(within(preview as HTMLElement).getByText(/canonical_url/)).toBeInTheDocument()
  })

  it('lists the repositories of the installation that was chosen', async () => {
    setConnections([githubConn])
    setRepos([alphaRepo])
    setBranches([])
    wrap(<NewProjectFromForgeDialog open onOpenChange={vi.fn()} onSelect={vi.fn()} />)
    fireEvent.click(screen.getByText(/github · install 111/).closest('button') as HTMLButtonElement)
    await waitFor(() => expect(screen.getByText('acme/alpha')).toBeInTheDocument())
    expect(mockUseForgeRepos).toHaveBeenCalledWith('github', '111')
  })

  it('takes a repository outside the installation by link, and says it is read-only', async () => {
    const onSelect = vi.fn()
    setConnections([githubConn])
    setRepos([alphaRepo])
    setBranches([mainBranch])
    mockResolveRepo.mockResolvedValue(keycloakRepo)
    wrap(<NewProjectFromForgeDialog open onOpenChange={vi.fn()} onSelect={onSelect} />)
    fireEvent.click(screen.getByText(/github · install 111/).closest('button') as HTMLButtonElement)
    await waitFor(() => expect(screen.getByText('acme/alpha')).toBeInTheDocument())

    fireEvent.change(screen.getByPlaceholderText('Search repositories, or paste a link…'), {
      target: { value: 'https://github.com/keycloak/keycloak' },
    })
    fireEvent.click(screen.getByRole('button', { name: /use by link/i }))

    await waitFor(() => expect(mockResolveRepo).toHaveBeenCalledWith('https://github.com/keycloak/keycloak'))
    expect(await screen.findByText(/the GitHub App is not installed on keycloak/i)).toBeInTheDocument()
    await waitFor(() => screen.getAllByText('main'))
    expect(screen.getByText(/access\s+= "read-only"/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /stage selection/i }))
    expect(onSelect).toHaveBeenCalledWith(expect.objectContaining({
      provider: 'github',
      provider_repo_id: 'keycloak/keycloak',
      full_name: 'keycloak/keycloak',
      installation_id: '111',
    }))
  })

  it('a link to a repository the installation lists is not called read-only', async () => {
    // Control: the forge resolved the link to a repository the listing already holds.
    setConnections([githubConn])
    setRepos([alphaRepo])
    setBranches([mainBranch])
    mockResolveRepo.mockResolvedValue(alphaRepo)
    wrap(<NewProjectFromForgeDialog open onOpenChange={vi.fn()} onSelect={vi.fn()} />)
    fireEvent.click(screen.getByText(/github · install 111/).closest('button') as HTMLButtonElement)
    await waitFor(() => expect(screen.getByText('acme/alpha')).toBeInTheDocument())
    fireEvent.change(screen.getByPlaceholderText('Search repositories, or paste a link…'), {
      target: { value: 'https://github.com/acme/alpha/tree/main' },
    })
    fireEvent.click(screen.getByRole('button', { name: /use by link/i }))
    await waitFor(() => screen.getAllByText('main'))
    expect(screen.queryByText(/read-only/i)).not.toBeInTheDocument()
  })

  it('shows why a link was refused and keeps what was pasted', async () => {
    setConnections([githubConn])
    setRepos([alphaRepo])
    setBranches([])
    const refusal = "github has no repository 'acme/secret' that your connection can see — check the link."
    mockResolveRepo.mockRejectedValue(
      new AxiosError('Request failed with status code 404', 'ERR_BAD_REQUEST', undefined, undefined, {
        status: 404,
        statusText: 'Not Found',
        headers: {},
        config: { headers: new AxiosHeaders() },
        data: { detail: refusal },
      }),
    )
    wrap(<NewProjectFromForgeDialog open onOpenChange={vi.fn()} onSelect={vi.fn()} />)
    fireEvent.click(screen.getByText(/github · install 111/).closest('button') as HTMLButtonElement)
    await waitFor(() => expect(screen.getByText('acme/alpha')).toBeInTheDocument())
    const search = screen.getByPlaceholderText('Search repositories, or paste a link…')
    fireEvent.change(search, { target: { value: 'acme/secret' } })
    fireEvent.click(screen.getByRole('button', { name: /use by link/i }))
    expect(await screen.findByRole('alert')).toHaveTextContent(refusal)
    expect(search).toHaveValue('acme/secret')
  })

  it('does not offer a link for search words', async () => {
    setConnections([gitlabConn])
    setRepos([alphaRepo, betaRepo])
    setBranches([])
    wrap(<NewProjectFromForgeDialog open onOpenChange={vi.fn()} onSelect={vi.fn()} />)
    fireEvent.click(screen.getByText('gitlab').closest('button') as HTMLButtonElement)
    await waitFor(() => expect(screen.getByText('acme/alpha')).toBeInTheDocument())
    fireEvent.change(screen.getByPlaceholderText('Search repositories, or paste a link…'), {
      target: { value: 'alpha service' },
    })
    expect(screen.queryByRole('button', { name: /use by link/i })).not.toBeInTheDocument()
  })
})
