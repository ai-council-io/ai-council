import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

// The real hooks run against a real QueryClient; only the HTTP layer is replaced. The
// defect these tests hold lived BETWEEN two hooks — a write through one, a stale answer
// from the other — so mocking the hooks themselves would test nothing.
const mockGet = vi.fn()
const mockPut = vi.fn()
const mockDelete = vi.fn()
const mockPost = vi.fn()
vi.mock('@/lib/api-client', () => ({
  apiClient: {
    get: (...args: unknown[]) => mockGet(...args),
    put: (...args: unknown[]) => mockPut(...args),
    delete: (...args: unknown[]) => mockDelete(...args),
    post: (...args: unknown[]) => mockPost(...args),
  },
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))

import { GitHubAppSection, type ConfigEntriesByKey } from './DeploymentConfigSection'
import { useForgeProvidersStatus } from '../api/use-forges'

const APP_ID = 'forge.github.app_id'
const PEM = 'forge.github.app_private_key_pem'

function entry(key: string, value: string | null = null) {
  return { key, value, updated_at: '2026-09-28T11:46:00Z', updated_by: 'admin' }
}

// What the install button reads: the provider status the page shows beside it.
function GitHubStatus() {
  const status = useForgeProvidersStatus()
  const github = status.data?.providers.find((p) => p.provider === 'github')
  return <p data-testid="github-status">{github ? String(github.configured) : 'loading'}</p>
}

function renderSection(byKey: ConfigEntriesByKey) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <GitHubStatus />
      <GitHubAppSection byKey={byKey} />
    </QueryClientProvider>,
  )
}

// What the gateway's providers status carries for GitHub (forge_oauth.get_providers_status;
// `callback_url` is `forge_redirect_uri("github")` there).
const CALLBACK = 'http://council.test/api/v1/auth/forge/github/callback'
const INSTALLATIONS = '/admin/forge-providers/github/installations'

function statusAnswers(...configured: boolean[]) {
  const answers = [...configured]
  mockGet.mockImplementation((url: string) => {
    // A configured App lists its installations (ADR-172); none here.
    if (url === INSTALLATIONS) return Promise.resolve({ data: { installations: [], complete: true } })
    if (url !== '/auth/forge/providers/status') throw new Error(`unexpected GET ${url}`)
    const next = answers.length > 1 ? answers.shift() : answers[0]
    return Promise.resolve({
      data: { providers: [{ provider: 'github', configured: next, callback_url: CALLBACK }] },
    })
  })
}

beforeEach(() => {
  mockGet.mockReset()
  mockPut.mockReset()
  mockDelete.mockReset()
  mockPost.mockReset()
})

describe('GitHubAppSection', () => {
  // Measured 2026-09-28: the admin saved the App ID and key, the test button said
  // "connection ok", and the install button beside it stayed "not configured" until the
  // page was reloaded. The save refreshed the config list; the provider status the install
  // button reads is a different query, and nothing told it the answer had changed.
  it('saving a field refreshes the provider status the install button reads', async () => {
    statusAnswers(false, true)
    mockPut.mockResolvedValue({ data: entry(APP_ID, '5107032') })
    renderSection({ [PEM]: entry(PEM) })

    await waitFor(() => expect(screen.getByTestId('github-status')).toHaveTextContent('false'))

    fireEvent.change(screen.getByLabelText('app id'), { target: { value: '5107032' } })
    fireEvent.click(screen.getAllByRole('button', { name: /save/i })[0])

    await waitFor(() => expect(screen.getByTestId('github-status')).toHaveTextContent('true'))
    expect(mockPut).toHaveBeenCalledWith(`/admin/system-config/${encodeURIComponent(APP_ID)}`, {
      value: '5107032',
    })
  })

  it('clearing a field refreshes it too', async () => {
    statusAnswers(true, false)
    mockDelete.mockResolvedValue({ data: { deleted: true } })
    renderSection({ [APP_ID]: entry(APP_ID, '5107032'), [PEM]: entry(PEM) })

    await waitFor(() => expect(screen.getByTestId('github-status')).toHaveTextContent('true'))

    fireEvent.click(screen.getAllByRole('button', { name: /^clear$/i })[0])
    fireEvent.click(await screen.findByRole('button', { name: /^clear$/i, hidden: false }))

    await waitFor(() => expect(screen.getByTestId('github-status')).toHaveTextContent('false'))
  })

  // GitHub's App page shows an App ID, a client ID, client secrets and private keys — no
  // "slug". The field that asked for one received the client secret (2026-09-28).
  it('asks only for what GitHub shows: the App ID and a private key', () => {
    statusAnswers(false)
    renderSection({})

    expect(screen.getByLabelText('app id')).toBeInTheDocument()
    expect(screen.getByLabelText('private key (pem)')).toBeInTheDocument()
    expect(screen.queryByText(/slug/i)).not.toBeInTheDocument()
    // Where to find each, and what NOT to paste.
    expect(screen.getByText(/generate a private key/i)).toBeInTheDocument()
    expect(screen.getByText(/client id and client secret are not needed/i)).toBeInTheDocument()
  })

  // Measured 2026-09-28: the App was installed on GitHub and Council never heard of it —
  // GitHub sends the person back only to the App's Setup URL, and none was registered. The
  // addresses to register are named as GitHub's App form names them, before the fields that
  // come from the App once it exists.
  it('names the addresses to register on GitHub, in GitHub’s own words', async () => {
    statusAnswers(false)
    renderSection({})

    // A dash until the status answers, then the address the gateway derived.
    await waitFor(() =>
      expect(screen.getByTestId('github-app-callback-url')).toHaveTextContent(CALLBACK),
    )
    expect(screen.getByTestId('github-app-setup-url')).toHaveTextContent(CALLBACK)
    expect(screen.getByTestId('github-app-homepage-url')).toHaveTextContent('http://council.test')
    expect(screen.getByText('callback url')).toBeInTheDocument()
    expect(screen.getByText('setup url')).toBeInTheDocument()
    expect(screen.getByText(/redirect on update/i)).toBeInTheDocument()
  })

  it('the test button unlocks with the App ID and key, and not with either alone', () => {
    statusAnswers(false)
    const { unmount } = renderSection({ [APP_ID]: entry(APP_ID, '5107032') })
    expect(screen.getByRole('button', { name: /test connection/i })).toBeDisabled()
    unmount()

    renderSection({ [APP_ID]: entry(APP_ID, '5107032'), [PEM]: entry(PEM) })
    expect(screen.getByRole('button', { name: /test connection/i })).toBeEnabled()
  })
})

describe('GitHubAppSection — installations (ADR-172)', () => {
  it('lists the App’s installations once it has an ID and a key, and asks GitHub nothing before', async () => {
    statusAnswers(true)
    const { unmount } = renderSection({ [APP_ID]: entry(APP_ID, '5107032') })
    await waitFor(() => expect(screen.getByTestId('github-status')).toHaveTextContent('true'))
    expect(screen.queryByTestId('app-installations')).toBeNull()
    expect(mockGet).not.toHaveBeenCalledWith(INSTALLATIONS)
    unmount()

    renderSection({ [APP_ID]: entry(APP_ID, '5107032'), [PEM]: entry(PEM) })
    expect(await screen.findByTestId('app-installations-empty')).toBeInTheDocument()
    expect(mockGet).toHaveBeenCalledWith(INSTALLATIONS)
  })
})
