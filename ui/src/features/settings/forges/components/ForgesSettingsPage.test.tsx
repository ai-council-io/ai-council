import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { toast } from 'sonner'
import ForgesSettingsPage from './ForgesSettingsPage'
import type { ForgeConnection } from '@/types/api'
import { UiExtensionProvider, type ForgeCardProps, type UiExtension } from '@/app/extension'

// Mock the api hooks at the module level so the page renders
// deterministically without a QueryClient or a network layer.
const mockUseForgeConnections = vi.fn()
const mockUseDisconnectForge = vi.fn()
const mockUseForgeProvidersStatus = vi.fn()
const mockStartForgeFlow = vi.fn<(provider: string, nextUrl?: string) => Promise<void>>()
const mockTestConnection = vi.fn()

vi.mock('../api/use-forges', async () => {
  const actual = await vi.importActual<typeof import('../api/use-forges')>(
    '../api/use-forges',
  )
  return {
    ...actual,
    useForgeConnections: (...args: unknown[]) => mockUseForgeConnections(...args),
    useDisconnectForge: (...args: unknown[]) => mockUseDisconnectForge(...args),
    useForgeProvidersStatus: (...args: unknown[]) =>
      mockUseForgeProvidersStatus(...args),
    startForgeFlow: (...args: [string, string?]) => mockStartForgeFlow(...args),
    useTestForgeConnection: () => ({
      mutate: mockTestConnection,
      isPending: false,
    }),
    // The App's installations (ADR-172) carry their own tests in GitHubAppInstallations.test.tsx;
    // this page renders without a QueryClient, so the read is answered here.
    useGitHubAppInstallations: () => ({
      data: { installations: [], complete: true },
      isLoading: false,
      isError: false,
      error: null,
    }),
  }
})

// A forge only a paid build connects has its card in that build's UI extension (ADR-230). Here it
// is a marker naming the connection the page hands it, so the GitHub queries below stay about the
// open row.
const mockExtensionCard = vi.fn()
const PAID_FORGE: UiExtension = {
  forgeCards: [
    {
      provider: 'bitbucket',
      Card: (props: ForgeCardProps) => {
        mockExtensionCard(props)
        return <div data-testid="extension-card">{props.connection?.account_username ?? 'no connection'}</div>
      },
    },
  ],
}

// Deployment-wide forge config (folded in from the removed
// /admin/forge-providers page) is admin-only. isAdmin drives both whether the
// block renders AND whether the admin-only query fires at all.
const mockIsAdmin = { value: false }
vi.mock('@/features/auth/hooks/use-auth', () => ({
  useAuth: () => ({ isAdmin: mockIsAdmin.value }),
}))

const mockUseSystemConfigEntries = vi.fn()
const mockSetSystemConfig = vi.fn()
const mockDeleteSystemConfig = vi.fn()
vi.mock('@/features/admin/system-config/api/use-system-config', () => ({
  useSystemConfigEntries: (...args: unknown[]) =>
    mockUseSystemConfigEntries(...args),
  useSetSystemConfig: () => ({ mutate: mockSetSystemConfig, isPending: false }),
  useDeleteSystemConfig: () => ({
    mutate: mockDeleteSystemConfig,
    isPending: false,
  }),
}))

// The page reads ?forge_error=<code> to surface a toast. A mutable holder
// lets each test inject a query string without a real Router.
const searchParamsState = { value: '' }
const mockSetSearchParams = vi.fn()
vi.mock('react-router', () => ({
  useSearchParams: () => [
    new URLSearchParams(searchParamsState.value),
    mockSetSearchParams,
  ],
}))

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), info: vi.fn(), error: vi.fn() },
}))

// jsdom lacks real navigation — trap it so "Connect" clicks don't throw.
const mockHref = vi.fn()
Object.defineProperty(window, 'location', {
  writable: true,
  value: {
    get href() {
      return ''
    },
    set href(url: string) {
      mockHref(url)
    },
  },
})

function setup(params: {
  connections?: ForgeConnection[]
  isLoading?: boolean
  isError?: boolean
  disconnectMutate?: ReturnType<typeof vi.fn>
  disconnectPending?: boolean
  disconnectVariables?: unknown
  // T1.11.d: provider configuration status — defaults to "both
  // configured" so existing tests stay green; the new banner-test
  // explicitly overrides to assert the not-configured path.
  providersStatus?: { provider: 'gitlab' | 'github' | 'bitbucket'; configured: boolean }[]
  providersStatusUndefined?: boolean
  providersStatusError?: boolean
  providersStatusRefetch?: ReturnType<typeof vi.fn>
  forgeError?: string
  // Deployment config block. Defaults to a non-admin, so every pre-existing
  // test keeps asserting exactly the surface a regular user sees.
  isAdmin?: boolean
  // A bare key is a SECRET (state-service sends no value); a [key, value]
  // tuple is a non-secret whose plaintext comes back.
  systemConfigKeys?: (string | [string, string])[]
  // The UI extension the app was started with; the open UI's by default.
  extension?: UiExtension
} = {}) {
  const {
    connections = [],
    isLoading = false,
    isError = false,
    disconnectMutate = vi.fn(),
    disconnectPending = false,
    disconnectVariables = undefined,
    // Every forge named: a build whose server names them all (ADR-230).
    providersStatus = [
      { provider: 'bitbucket', configured: true },
      { provider: 'gitlab', configured: true },
      { provider: 'github', configured: true },
    ],
    providersStatusUndefined = false,
    providersStatusError = false,
    providersStatusRefetch = vi.fn(),
    forgeError = '',
    isAdmin = false,
    systemConfigKeys = [],
    extension = {},
  } = params

  mockIsAdmin.value = isAdmin
  mockUseSystemConfigEntries.mockReturnValue({
    data: {
      entries: systemConfigKeys.map((k) => {
        const [key, value] = Array.isArray(k) ? k : [k, null]
        return {
          key,
          value,
          updated_at: '2026-08-01T10:00:00Z',
          updated_by: 'admin@ai-council.local',
        }
      }),
    },
  })

  searchParamsState.value = forgeError ? `forge_error=${forgeError}` : ''

  mockUseForgeConnections.mockReturnValue({
    data: { connections },
    isLoading,
    isError,
    refetch: vi.fn(),
  })
  mockUseDisconnectForge.mockReturnValue({
    mutate: disconnectMutate,
    isPending: disconnectPending,
    variables: disconnectVariables,
  })
  mockUseForgeProvidersStatus.mockReturnValue({
    data: providersStatusUndefined || providersStatusError ? undefined : { providers: providersStatus },
    isPending: providersStatusUndefined,
    isError: providersStatusError,
    refetch: providersStatusRefetch,
  })

  return render(
    <UiExtensionProvider value={extension}>
      <ForgesSettingsPage />
    </UiExtensionProvider>,
  )
}

describe('ForgesSettingsPage', () => {
  beforeEach(() => {
    mockHref.mockClear()
    mockUseForgeProvidersStatus.mockReset()
    mockUseForgeConnections.mockReset()
    mockUseDisconnectForge.mockReset()
    mockStartForgeFlow.mockReset()
    mockSetSearchParams.mockReset()
    searchParamsState.value = ''
    vi.mocked(toast.error).mockClear()
    vi.mocked(toast.success).mockClear()
    vi.mocked(toast.info).mockClear()
  })

  it('says in one line which forges come with AI Council Enterprise (OC-10.2)', () => {
    setup()

    expect(screen.getByText(/Available in AI Council Enterprise: GitLab and Bitbucket\./)).toBeInTheDocument()
  })

  it('renders manifest header with total count', () => {
    setup({
      connections: [
        {
          provider: 'github',
          installation_id: '110',
          repos_count: 2,
          scopes: [],
          connected_at: 1_700_000_000,
          auth_method: '',
          account_username: '',
          token_login: '',
        },
        {
          provider: 'github',
          installation_id: '111',
          repos_count: 3,
          scopes: [],
          connected_at: 1_700_000_000,
          auth_method: '',
          account_username: '',
          token_login: '',
        },
      ],
    })

    expect(screen.getByText('Forge access manifest')).toBeInTheDocument()
    // Ledger strip shows padded total; section headers are padded numbers too,
    // so we anchor on the "total" label and then its sibling numeric.
    const totalLabel = screen.getByText('total')
    expect(totalLabel.parentElement).toHaveTextContent(/02/)
  })

  it("hands an extension forge's connection to its card and counts it in the ledger", () => {
    setup({
      extension: PAID_FORGE,
      connections: [
        {
          provider: 'bitbucket',
          installation_id: '',
          repos_count: 0,
          scopes: [],
          connected_at: 1_700_000_000,
          auth_method: 'personal_token',
          account_username: 'jdoe',
          token_login: '',
        },
      ],
    })

    expect(screen.getByTestId('extension-card')).toHaveTextContent('jdoe')
    expect(mockExtensionCard).toHaveBeenLastCalledWith(expect.objectContaining({ isPending: false }))
    expect(screen.getByText('total').parentElement).toHaveTextContent(/01/)
    expect(screen.getByText('bitbucket').previousElementSibling).toHaveClass('text-emerald-500')
    expect(screen.getByText('github · 0').previousElementSibling).not.toHaveClass('text-emerald-500')
  })

  it('renders GitHub installations table', () => {
    setup({
      connections: [
        {
          provider: 'github',
          installation_id: '111',
          repos_count: 5,
          scopes: [],
          connected_at: 1_700_000_000,
          auth_method: '',
          account_username: '',
          token_login: '',
        },
        {
          provider: 'github',
          installation_id: '222',
          repos_count: 1,
          scopes: [],
          connected_at: 1_700_001_000,
          auth_method: '',
          account_username: '',
          token_login: '',
        },
      ],
    })

    expect(screen.getByText('111')).toBeInTheDocument()
    expect(screen.getByText('222')).toBeInTheDocument()
    expect(screen.getByText('5')).toBeInTheDocument()
    expect(screen.getByText('1')).toBeInTheDocument()
    // "2 installs" pluralised on status chip
    expect(screen.getByText(/2 installs/)).toBeInTheDocument()
  })

  it('remove on a GitHub installation fires mutate with installation_id', async () => {
    const mutate = vi.fn()
    setup({
      connections: [
        {
          provider: 'github',
          installation_id: '42',
          repos_count: 1,
          scopes: [],
          connected_at: 1_700_000_000,
          auth_method: '',
          account_username: '',
          token_login: '',
        },
      ],
      disconnectMutate: mutate,
    })

    fireEvent.click(screen.getByRole('button', { name: /^remove$/i }))
    await waitFor(() => {
      expect(screen.getByText(/Remove GitHub installation\?/)).toBeInTheDocument()
    })
    const allRemoveButtons = screen.getAllByRole('button', { name: /^remove$/i })
    // The modal's confirm button is the last "remove" in the DOM.
    fireEvent.click(allRemoveButtons[allRemoveButtons.length - 1])

    expect(mutate).toHaveBeenCalledWith(
      { provider: 'github', installation_id: '42' },
      expect.any(Object),
    )
  })

  it('shows error card on load failure', () => {
    setup({ isError: true })
    expect(
      screen.getByText(/Could not load your forge connections/),
    ).toBeInTheDocument()
  })

  it('shows loading spinner while fetching', () => {
    setup({ isLoading: true })
    // Manifest header is NOT rendered during loading.
    expect(screen.queryByText('Forge access manifest')).not.toBeInTheDocument()
  })

  // A card only for a forge the server names (ADR-230): the open build carries no Bitbucket, and
  // a card for it would offer a connection the server refuses.
  describe('only the forges the server names have a card', () => {
    it('an open build draws no Bitbucket card and no Bitbucket mark', () => {
      setup({
        providersStatus: [
          { provider: 'gitlab', configured: true },
          { provider: 'github', configured: true },
        ],
        extension: PAID_FORGE,
      })
      expect(screen.queryByTestId('extension-card')).toBeNull()
      expect(screen.queryByText('bitbucket')).toBeNull()
      expect(screen.getByText('github · 0')).toBeInTheDocument()
    })

    it('the open UI has no card of its own for a forge only an extension brings', () => {
      // A server that names GitLab and Bitbucket, under the open UI: there is nothing to draw them
      // with, and the open tree knows neither (ADR-230 rule 3, OC-D2).
      setup()
      for (const name of ['GitLab', 'gitlab', 'Bitbucket', 'bitbucket']) {
        expect(screen.queryByText(name)).toBeNull()
      }
      expect(screen.getByText('GitHub')).toBeInTheDocument()
      expect(screen.getByText('total').parentElement).toHaveTextContent(/00/)
    })

    it('GitHub is the first card of the open page', () => {
      setup()
      expect(screen.getByText('GitHub').previousElementSibling).toHaveTextContent('01')
    })

    it('a forge the server leaves out loses its card, whichever it is', () => {
      setup({ providersStatus: [{ provider: 'bitbucket', configured: true }], extension: PAID_FORGE })
      expect(screen.getByTestId('extension-card')).toBeInTheDocument()
      expect(screen.queryByText('gitlab')).toBeNull()
      expect(screen.queryByText(/^github · /)).toBeNull()
    })

    it('draws no card until the server has named its forges', () => {
      setup({ providersStatusUndefined: true, extension: PAID_FORGE })
      expect(screen.queryByTestId('extension-card')).toBeNull()
      expect(screen.queryByText('Forge access manifest')).toBeNull()
    })

    it('says so when the server did not name them, and asks again on retry', () => {
      const refetch = vi.fn()
      setup({ providersStatusError: true, providersStatusRefetch: refetch, extension: PAID_FORGE })
      expect(screen.getByRole('alert')).toHaveTextContent(/could not learn which forges/i)
      expect(screen.queryByTestId('extension-card')).toBeNull()
      fireEvent.click(within(screen.getByRole('alert')).getByRole('button', { name: /retry/i }))
      expect(refetch).toHaveBeenCalled()
    })
  })

  // No global "contact your admin" banner: each card says its own state.
  describe('provider-not-configured Connect gating', () => {
    it('never renders the removed global admin-misconfig banner', () => {
      setup({ providersStatus: [{ provider: 'github', configured: false }] })
      expect(
        screen.queryByText('No forge provider is configured yet.'),
      ).not.toBeInTheDocument()
      expect(screen.getByRole('button', { name: /not configured/i })).toBeDisabled()
    })
  })

  // Deployment-wide forge config, folded in from the deleted
  // /admin/forge-providers page.
  // GitHub's App is the only forge config that is deployment-wide.
  describe('GitHub App config (admin-only)', () => {
    const GH_KEYS = ['forge.github.app_id', 'forge.github.app_private_key_pem']

    it('non-admin: no admin block, and the admin query never fires', () => {
      setup({ connections: [], isAdmin: false })

      expect(screen.queryByText(/^admin only$/i)).not.toBeInTheDocument()
      expect(screen.queryByLabelText('app id status')).not.toBeInTheDocument()
      // /admin/system-config sits behind require_admin — firing it for a
      // non-admin means a 403 on every visit to this page.
      expect(mockUseSystemConfigEntries).toHaveBeenCalledWith({ enabled: false })
    })

    it('admin: exactly one admin block, on GitHub', () => {
      setup({ connections: [], isAdmin: true, systemConfigKeys: GH_KEYS })

      expect(screen.getAllByText(/^admin only$/i)).toHaveLength(1)
      expect(screen.getByLabelText('app id status')).toBeInTheDocument()
      expect(screen.getByLabelText('private key (pem) status')).toBeInTheDocument()
      expect(mockUseSystemConfigEntries).toHaveBeenCalledWith({ enabled: true })
    })

    // A non-secret rendered as an empty box beside a "configured" badge reads
    // as "unset" and gives the admin no way to check what is stored.
    it('shows the stored value for a non-secret key', () => {
      setup({
        connections: [],
        isAdmin: true,
        systemConfigKeys: [['forge.github.app_id', '5107032']],
      })
      expect(screen.getByDisplayValue('5107032')).toBeInTheDocument()
    })

    it('keeps a secret hidden and says so', () => {
      setup({ connections: [], isAdmin: true, systemConfigKeys: GH_KEYS })

      const boxes = screen.getAllByRole('textbox')
      expect(boxes[boxes.length - 1]).toHaveValue('')
      expect(
        screen.getAllByText(/stored value is hidden/i).length,
      ).toBeGreaterThan(0)
    })

    // One upsert, one verb. The page used to flip save→rotate once a key was
    // set, which read as a second, different action.
    it('never labels the write action "rotate"', () => {
      setup({ connections: [], isAdmin: true, systemConfigKeys: GH_KEYS })
      expect(
        screen.queryByRole('button', { name: /rotate/i }),
      ).not.toBeInTheDocument()
    })

    it('github needs its App ID and key before its test button unlocks', () => {
      setup({
        connections: [],
        isAdmin: true,
        systemConfigKeys: [GH_KEYS[0]],
      })
      // GitHub's test is gated on both its App ID and its key.
      const tests = screen.getAllByRole('button', { name: /test connection/i })
      expect(tests[tests.length - 1]).toBeDisabled()
    })
  })

  // M5: OAuth-callback failure surfaced from ?forge_error=<code>.
  describe('forge_error query param (M5)', () => {
    it('shows a toast for ?forge_error=state_invalid and strips the param', () => {
      setup({ forgeError: 'state_invalid' })
      expect(toast.error).toHaveBeenCalledWith(
        'That sign-in link expired or was already used. Start the connection again.',
      )
      // Param removed via replace so a reload doesn't re-toast.
      expect(mockSetSearchParams).toHaveBeenCalledWith(
        expect.any(URLSearchParams),
        { replace: true },
      )
    })

    it('does not toast when no forge_error is present', () => {
      setup({ connections: [] })
      expect(toast.error).not.toHaveBeenCalled()
    })

    it.each([
      ['forge_internal_address', /edit.*AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL/i],
      ['forge_metadata_address', /cloud metadata.*edit/i],
      ['forge_dns_temporary', /DNS resolver.*start the connection again/i],
      ['forge_reauth_required', /reconnect your forge account/i],
      ['forge_oauth_client', /check the OAuth application credentials/i],
      ['forge_token_response', /invalid OAuth token response/i],
    ])('shows the action for %s and clears it from the URL', (code, guidance) => {
      setup({ forgeError: code })
      expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(guidance))
      expect(mockSetSearchParams).toHaveBeenCalledWith(new URLSearchParams(), { replace: true })
      if (code === 'forge_metadata_address') {
        expect(toast.error).not.toHaveBeenCalledWith(expect.stringContaining('AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL'))
      }
    })
  })
})
