import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

// The real hook runs against a real QueryClient; only the HTTP layer is replaced, so the URL
// the component asks and the shape it reads are the ones the gateway serves.
const mockGet = vi.fn()
vi.mock('@/lib/api-client', () => ({
  apiClient: { get: (...args: unknown[]) => mockGet(...args) },
}))

import { GitHubAppInstallations } from './GitHubAppInstallations'

const URL = '/admin/forge-providers/github/installations'

// What `GET /admin/forge-providers/github/installations` answers (api_gateway
// routes/forge_admin.list_app_installations; AppInstallationView, one field per proto field).
function installation(over: Record<string, unknown> = {}) {
  return {
    installation_id: '165778124',
    account_login: 'wirbi',
    account_type: 'User',
    repository_selection: 'selected',
    html_url: 'https://github.com/settings/installations/165778124',
    installed_at: 1790599073,
    recorded: true,
    recorded_for_user_id: '41a10e93-d6d8-45eb-98a8-2d635d2f7bde',
    recorded_for_email: 'admin@ai-council.local',
    suspended: false,
    ...over,
  }
}

function answers(data: unknown) {
  mockGet.mockImplementation((url: string) => {
    if (url !== URL) throw new Error(`unexpected GET ${url}`)
    return Promise.resolve({ data })
  })
}

function renderList() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <GitHubAppInstallations />
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  mockGet.mockReset()
})

describe('GitHubAppInstallations (ADR-172)', () => {
  it('marks each installation recorded or not, and tells the unrecorded one how to be recorded', async () => {
    answers({
      installations: [
        installation(),
        installation({
          installation_id: '170000001',
          account_login: 'acme',
          account_type: 'Organization',
          repository_selection: 'all',
          html_url: 'https://github.com/organizations/acme/settings/installations/170000001',
          recorded: false,
          recorded_for_user_id: null,
          recorded_for_email: null,
        }),
      ],
      complete: true,
    })
    renderList()

    const rows = await screen.findAllByTestId('app-installation')
    expect(rows).toHaveLength(2)

    const recorded = rows[0]
    expect(recorded).toHaveTextContent('wirbi')
    expect(recorded).toHaveTextContent(/recorded/i)
    expect(recorded).toHaveTextContent('admin@ai-council.local')
    expect(within(recorded).queryByTestId('app-installation-remedy')).toBeNull()

    const unrecorded = rows[1]
    expect(unrecorded).toHaveTextContent('acme')
    expect(unrecorded).toHaveTextContent(/not recorded/i)
    // The way it gets recorded: its owner goes through Install, GitHub opens the installation,
    // Save brings them back through the Setup URL.
    expect(within(unrecorded).getByTestId('app-installation-remedy')).toHaveTextContent(/save/i)
    expect(within(unrecorded).getByRole('link', { name: /open on github/i })).toHaveAttribute(
      'href', 'https://github.com/organizations/acme/settings/installations/170000001',
    )

    expect(screen.getByTestId('app-installations-summary')).toHaveTextContent('2 on GitHub')
    expect(screen.getByTestId('app-installations-summary')).toHaveTextContent('1 not recorded')
  })

  it('says a partial list is partial', async () => {
    answers({ installations: [installation()], complete: false })
    renderList()
    expect(await screen.findByTestId('app-installations-partial')).toBeInTheDocument()
  })

  it('does not call an empty list "all recorded"', async () => {
    answers({ installations: [], complete: true })
    renderList()
    const empty = await screen.findByTestId('app-installations-empty')
    expect(empty).toHaveTextContent(/not installed/i)
  })

  it('shows the server’s sentence when the list could not be read, not an empty list', async () => {
    mockGet.mockRejectedValue(
      Object.assign(new Error('Request failed with status code 503'), {
        isAxiosError: true,
        response: {
          status: 503,
          data: { detail: 'state-service did not answer which installations Council recorded' },
        },
      }),
    )
    renderList()
    await waitFor(() =>
      expect(screen.getByTestId('app-installations-error')).toHaveTextContent('state-service did not answer'),
    )
    expect(screen.queryByTestId('app-installations-empty')).toBeNull()
  })

  it('names a suspended installation', async () => {
    answers({ installations: [installation({ suspended: true })], complete: true })
    renderList()
    expect(await screen.findByTestId('app-installation')).toHaveTextContent(/suspended/i)
  })

  it('shows an unknown install time as a dash, not 1970', async () => {
    answers({ installations: [installation({ installed_at: null })], complete: true })
    renderList()
    const row = await screen.findByTestId('app-installation')
    expect(row).not.toHaveTextContent('1970')
    expect(row).toHaveTextContent('—')
  })
})
