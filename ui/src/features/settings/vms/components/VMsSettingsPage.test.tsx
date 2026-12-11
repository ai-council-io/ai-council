import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import VMsSettingsPage from './VMsSettingsPage'
import type { CreateVMResponse, DeveloperVM } from '@/types/api'

// ---- Hook mocks ------------------------------------------------------------

const {
  mockUseVMs, mockMutateAsync, mockCreateVM,
  mockRevokeMutate, mockUseRevokeVM,
  mockDeleteMutate, mockUseDeleteVM,
  mockUseSetVMHost, mockSetHostMutateAsync,
  mockUseUpdateToolkit, mockUpdateMutate,
  mockToastSuccess, mockToastError,
  mockUsePermissions, mockUseActiveCompany,
} = vi.hoisted(() => ({
  mockUseVMs: vi.fn(),
  mockMutateAsync: vi.fn(),
  mockCreateVM: vi.fn(),
  mockRevokeMutate: vi.fn(),
  mockUseRevokeVM: vi.fn(),
  mockDeleteMutate: vi.fn(),
  mockUseDeleteVM: vi.fn(),
  mockUseSetVMHost: vi.fn(),
  mockSetHostMutateAsync: vi.fn(),
  mockUseUpdateToolkit: vi.fn(),
  mockUpdateMutate: vi.fn(),
  mockToastSuccess: vi.fn(),
  mockToastError: vi.fn(),
  mockUsePermissions: vi.fn(),
  mockUseActiveCompany: vi.fn(),
}))

vi.mock('../api/use-vms', () => ({
  useVMs: (...args: unknown[]) => mockUseVMs(...args),
  useCreateVM: (...args: unknown[]) => mockCreateVM(...args),
  useRevokeVM: (...args: unknown[]) => mockUseRevokeVM(...args),
  useDeleteVM: (...args: unknown[]) => mockUseDeleteVM(...args),
  useSetVMHost: (...args: unknown[]) => mockUseSetVMHost(...args),
  useUpdateToolkit: (...args: unknown[]) => mockUseUpdateToolkit(...args),
}))

vi.mock('sonner', () => ({
  toast: {
    success: mockToastSuccess, info: vi.fn(), error: mockToastError,
  },
}))

// RBAC (ADR-041): the page gates the per-row "access" action on
// canManageAccess (isPlatformAdmin || isCompanyManager) from usePermissions().
// Delegate to a hoisted mock so setup() can grant/deny it per test; this also
// keeps the page QueryClientProvider-free (the real hook calls useQuery).
vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: (...args: unknown[]) => mockUsePermissions(...args),
}))

// Company scope (ADR-041): the empty state names the active company so an
// empty list is not mistaken for "nothing exists anywhere". Stubbed here for
// the same reason as the hooks above — the real one calls useQuery, and these
// render tests stay QueryClientProvider-free.
vi.mock('@/features/companies/api/use-companies', () => ({
  useActiveCompany: (...args: unknown[]) => mockUseActiveCompany(...args),
}))

// Resource history (2026-08-10): the row's sparklines call useQuery. Stubbed for
// the same reason as the hooks above — these render tests stay
// QueryClientProvider-free, and a sparkline needs two samples to draw anything,
// so an empty series is the honest default for a page-level render test.
vi.mock('../api/use-vm-resource-history', () => ({
  useVmResourceHistory: () => ({ data: undefined }),
}))

vi.mock('@/features/companies/components/CompanyScopeNote', () => ({
  CompanyScopeNote: ({ what }: { what: string }) =>
    mockUseActiveCompany().canSwitch
      ? <p>Missing {what}? They may be in another company.</p>
      : null,
}))

// ---- Fixtures --------------------------------------------------------------

function vm(overrides: Partial<DeveloperVM> = {}): DeveloperVM {
  return {
    id: 'vm-1',
    user_id: 'user-1',
    name: 'laptop',
    enrollment_status: 'pending',
    first_connected_at: 0,
    last_seen_at: 0,
    revoked_at: 0,
    metadata: {},
    created_at: 1_700_000_000,
    vm_host: '',
    installed_bundle_id: '',
    agent_version: '',
    update_status: '',
    update_error: '',
    toolkit_updated_at: 0,
    requested_bundle_id: '',
    latest_bundle_id: '',
    latest_display_version: '',
    // Host resources. The default is a VM that has never reported one —
    // resources_at: 0 — which is what every VM looked like before 2026-08-10 and
    // is deliberately NOT the same as a machine measuring zeros.
    cpu_pct: 0,
    mem_used_bytes: 0,
    mem_total_bytes: 0,
    disk_used_bytes: 0,
    disk_total_bytes: 0,
    resources_at: 0,
    // ADR-120: the gateway decides per row whether the caller may act on it.
    may_manage: true,
    // RN-D21: and whether they may run a task on it, and which companies it is open to.
    may_run_tasks: true,
    shared_company_ids: [],
    placement: 'vm',
    ...overrides,
  }
}

function stubCreateResponse(): CreateVMResponse {
  return {
    vm: vm({ id: 'vm-new', name: 'laptop' }),
    token: 'eyJfake.token.jwt',
    expires_at: 1_800_000_000,
    install_command: 'AI_COUNCIL_API_TOKEN=eyJfake.token.jwt bash install.sh',
  }
}

interface SetupParams {
  vms?: DeveloperVM[]
  isLoading?: boolean
  isError?: boolean
  createPending?: boolean
  revokePending?: boolean
  deletePending?: boolean
  deleteVmId?: string
  updatePending?: boolean
  updateVmId?: string
  canManageAccess?: boolean
  /** `Developer VMs · Edit` — enrolling a VM. */
  canEnrol?: boolean
}

function setup(params: SetupParams = {}) {
  const {
    vms = [],
    isLoading = false,
    isError = false,
    createPending = false,
    revokePending = false,
    deletePending = false,
    deleteVmId,
    updatePending = false,
    updateVmId,
    canManageAccess = true,
    canEnrol = true,
  } = params

  mockUsePermissions.mockReturnValue({
    can: (rt: string, feature: string, action: string) =>
      rt === 'settings' && feature === 'vms' && action === 'edit' ? canEnrol : canManageAccess,
    isPlatformAdmin: canManageAccess,
    isCompanyManager: false,
    permissions: [],
  })

  mockUseVMs.mockReturnValue({
    data: { vms },
    isLoading,
    isError,
    refetch: vi.fn(),
  })
  mockCreateVM.mockReturnValue({
    mutateAsync: mockMutateAsync,
    isPending: createPending,
  })
  mockUseRevokeVM.mockReturnValue({
    mutate: mockRevokeMutate,
    isPending: revokePending,
    variables: undefined,
  })
  mockUseDeleteVM.mockReturnValue({
    mutate: mockDeleteMutate,
    isPending: deletePending,
    variables: deleteVmId ? { vm_id: deleteVmId } : undefined,
  })
  mockUseSetVMHost.mockReturnValue({
    mutateAsync: mockSetHostMutateAsync,
    isPending: false,
  })
  mockUseUpdateToolkit.mockReturnValue({
    mutate: mockUpdateMutate,
    isPending: updatePending,
    variables: updateVmId ? { vm_id: updateVmId } : undefined,
  })

  return render(<VMsSettingsPage />)
}

// ---- Tests -----------------------------------------------------------------

describe('VMsSettingsPage', () => {
  beforeEach(() => {
    mockUseVMs.mockReset()
    mockCreateVM.mockReset()
    mockUseRevokeVM.mockReset()
    mockUseDeleteVM.mockReset()
    mockMutateAsync.mockReset()
    mockRevokeMutate.mockReset()
    mockDeleteMutate.mockReset()
    mockUseSetVMHost.mockReset()
    mockSetHostMutateAsync.mockReset()
    mockToastSuccess.mockReset()
    mockToastError.mockReset()
    // Default to a manager so tests not driven through setup() (direct renders)
    // still get a valid, permissive permissions object. setup() overrides this.
    mockUsePermissions.mockReturnValue({
      can: () => true,
      isPlatformAdmin: true,
      isCompanyManager: true,
      permissions: [],
    })
    // Single-company by default: the scope is unambiguous, so the plain copy
    // stands. Tests that care flip canSwitch on.
    mockUseActiveCompany.mockReturnValue({ name: 'Acme Corp', canSwitch: false })
    // Fallback to a clipboard stub so copy buttons don't blow up in jsdom.
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
      configurable: true,
    })
  })

  it('renders manifest header with counts', () => {
    setup({ vms: [] })
    expect(screen.getByRole('heading', { name: /Developer VMs/ })).toBeInTheDocument()
    expect(screen.getByText(/developer-vms/i)).toBeInTheDocument()
    // total 00
    expect(screen.getByText('00')).toBeInTheDocument()
  })

  it('shows empty state CTA when no VMs exist', () => {
    setup({ vms: [] })
    expect(screen.getByText('No VMs enrolled yet.')).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: /enrol your first vm/i }),
    ).toBeInTheDocument()
  })

  // ADR-041: a company-scoped list that comes back empty is ambiguous —
  // nothing exists, or nothing exists *here*. Measured 2026-07-28: a user was
  // landed in a company holding none of their VMs and read the empty list as
  // "my VMs are gone".
  it('names the active company when the user could be in the wrong one', () => {
    mockUseActiveCompany.mockReturnValue({ name: 'Acme Corp', canSwitch: true })
    setup({ vms: [] })
    expect(screen.getByText('No VMs in Acme Corp.')).toBeInTheDocument()
    expect(screen.queryByText('No VMs enrolled yet.')).toBeNull()
    // …and offers the way out.
    expect(
      screen.getByText(/may be in another company/i),
    ).toBeInTheDocument()
  })

  it('keeps the plain copy when there is only one company', () => {
    // Naming a scope the user cannot leave is noise, not information.
    mockUseActiveCompany.mockReturnValue({ name: 'Acme Corp', canSwitch: false })
    setup({ vms: [] })
    expect(screen.getByText('No VMs enrolled yet.')).toBeInTheDocument()
    expect(screen.queryByText(/another company/i)).toBeNull()
  })

  it('leaves a non-empty list alone', () => {
    mockUseActiveCompany.mockReturnValue({ name: 'Acme Corp', canSwitch: true })
    setup({ vms: [vm({ name: 'laptop', enrollment_status: 'online' })] })
    expect(screen.queryByText(/another company/i)).toBeNull()
  })

  it('hides revoked VMs by default and shows revoke only on active rows', () => {
    setup({
      vms: [
        vm({ id: 'vm-1', name: 'laptop', enrollment_status: 'online' }),
        vm({ id: 'vm-2', name: 'desktop', enrollment_status: 'revoked' }),
      ],
    })
    // Active VM is visible; the revoked one is hidden behind the toggle.
    expect(screen.getByText('laptop')).toBeInTheDocument()
    expect(screen.queryByText('desktop')).toBeNull()
    // Exactly one revoke button — for the single active row.
    const revokeBtns = screen.getAllByRole('button', { name: /^revoke$/i })
    expect(revokeBtns).toHaveLength(1)
  })

  // RBAC (ADR-041): the per-row "access" action is gated on canManageAccess
  // (platform admin or company manager). A plain developer must not see it.
  it('shows the access action for a manager on an active row', () => {
    setup({
      vms: [vm({ id: 'vm-1', name: 'laptop', enrollment_status: 'online' })],
      canManageAccess: true,
    })
    expect(screen.getByTestId('vm-access-vm-1')).toBeInTheDocument()
  })

  it('hides the access action from a caller who neither manages the VM nor its role grants', () => {
    setup({
      vms: [vm({ id: 'vm-1', name: 'laptop', enrollment_status: 'online', may_manage: false })],
      canManageAccess: false,
    })
    // The row still renders...
    expect(screen.getByText('laptop')).toBeInTheDocument()
    // ...but there is nothing on it for this caller to share: not its companies (RN-D21, whoever
    // manages the VM), not its role grants (Company Managers and platform admins).
    expect(screen.queryByTestId('vm-access-vm-1')).toBeNull()
  })

  it('reveals revoked VMs (with a remove action) via the show-revoked toggle', () => {
    setup({
      vms: [
        vm({ id: 'vm-1', name: 'laptop', enrollment_status: 'online' }),
        vm({ id: 'vm-2', name: 'desktop', enrollment_status: 'revoked' }),
      ],
    })
    // Toggle advertises the hidden count.
    const toggle = screen.getByTestId('toggle-show-revoked')
    expect(toggle.textContent?.toLowerCase()).toContain('show revoked')
    expect(toggle.textContent).toContain('1')

    fireEvent.click(toggle)

    // Revoked row now visible, carrying a remove (not revoke) action.
    expect(screen.getByText('desktop')).toBeInTheDocument()
    expect(screen.getByTestId('vm-remove-vm-2')).toBeInTheDocument()
    // Still exactly one revoke button (the active row); revoked rows get remove.
    expect(screen.getAllByRole('button', { name: /^revoke$/i })).toHaveLength(1)
  })

  it('shows no toggle when there are no revoked VMs', () => {
    setup({
      vms: [vm({ id: 'vm-1', name: 'laptop', enrollment_status: 'online' })],
    })
    expect(screen.queryByTestId('toggle-show-revoked')).toBeNull()
  })

  it('shows the all-revoked hint when every VM is revoked and hidden', () => {
    setup({
      vms: [vm({ id: 'vm-1', name: 'laptop', enrollment_status: 'revoked' })],
    })
    // Not the "no VMs enrolled" empty state — a distinct hidden-revoked hint.
    expect(screen.queryByText('No VMs enrolled yet.')).toBeNull()
    expect(screen.getByTestId('all-revoked-hint')).toBeInTheDocument()
  })

  it('requires confirmation before permanently removing a revoked VM', () => {
    setup({
      vms: [vm({ id: 'vm-2', name: 'desktop', enrollment_status: 'revoked' })],
    })
    // Reveal the revoked row first.
    fireEvent.click(screen.getByTestId('toggle-show-revoked'))
    fireEvent.click(screen.getByTestId('vm-remove-vm-2'))

    // Permanent-removal confirmation modal appears.
    expect(screen.getByText(/Remove this VM permanently\?/)).toBeInTheDocument()

    // Confirming fires the delete mutation with the VM id.
    const confirmBtns = screen.getAllByRole('button', { name: /^remove$/i })
    fireEvent.click(confirmBtns[confirmBtns.length - 1])
    expect(mockDeleteMutate).toHaveBeenCalledTimes(1)
    expect(mockDeleteMutate.mock.calls[0][0]).toEqual({ vm_id: 'vm-2' })
  })

  it('opens add modal and submits with selected scopes + expiry', async () => {
    mockMutateAsync.mockResolvedValue(stubCreateResponse())
    setup({ vms: [] })
    fireEvent.click(screen.getByRole('button', { name: /enrol your first vm/i }))

    const nameInput = await screen.findByLabelText(/Name/i)
    fireEvent.change(nameInput, { target: { value: 'laptop' } })

    fireEvent.click(screen.getByRole('button', { name: /Enrol VM/i }))

    await waitFor(() => {
      expect(mockMutateAsync).toHaveBeenCalledTimes(1)
    })
    const payload = mockMutateAsync.mock.calls[0][0]
    expect(payload.name).toBe('laptop')
    expect(payload.expires_days).toBe(30)
    // Default scopes: exec + dev_server; analysis is opt-in.
    expect(payload.scopes).toEqual(expect.arrayContaining(['exec', 'dev_server']))
    expect(payload.scopes).not.toContain('analysis')
  })

  it('shows one-shot token + install command after successful create', async () => {
    mockMutateAsync.mockResolvedValue(stubCreateResponse())
    setup({ vms: [] })
    fireEvent.click(screen.getByRole('button', { name: /enrol your first vm/i }))
    fireEvent.change(await screen.findByLabelText(/Name/i), {
      target: { value: 'laptop' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Enrol VM/i }))

    // Token phase visible.
    expect(
      await screen.findByText(/token issued once/i),
    ).toBeInTheDocument()
    expect(screen.getByText('eyJfake.token.jwt')).toBeInTheDocument()
    expect(
      screen.getByText(/AI_COUNCIL_API_TOKEN=eyJfake.token.jwt bash install.sh/),
    ).toBeInTheDocument()
  })

  it('copies token + install command via clipboard buttons', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    })
    mockMutateAsync.mockResolvedValue(stubCreateResponse())
    setup({ vms: [] })
    fireEvent.click(screen.getByRole('button', { name: /enrol your first vm/i }))
    fireEvent.change(await screen.findByLabelText(/Name/i), {
      target: { value: 'laptop' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Enrol VM/i }))

    await screen.findByText(/token issued once/i)
    fireEvent.click(screen.getByTestId('copy-token-btn'))
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith('eyJfake.token.jwt')
    })
    fireEvent.click(screen.getByTestId('copy-install-btn'))
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith(
        'AI_COUNCIL_API_TOKEN=eyJfake.token.jwt bash install.sh',
      )
    })
  })

  it('requires confirmation before revoking a VM', () => {
    setup({
      vms: [vm({ id: 'vm-1', name: 'laptop', enrollment_status: 'online' })],
    })
    fireEvent.click(screen.getByRole('button', { name: /^revoke$/i }))

    // Confirmation modal appears — VM name is echoed as itemName hint.
    expect(
      screen.getByText(/Revoke this VM\?/),
    ).toBeInTheDocument()
    expect(screen.getAllByText('laptop').length).toBeGreaterThan(1)

    // Actually revoking hits the mutation.
    const confirmBtn = screen.getAllByRole('button', { name: /^revoke$/i })
    fireEvent.click(confirmBtn[confirmBtn.length - 1])
    expect(mockRevokeMutate).toHaveBeenCalledTimes(1)
    expect(mockRevokeMutate.mock.calls[0][0]).toEqual({ vm_id: 'vm-1' })
  })

  it('surfaces error banner on load failure with retry action', () => {
    mockUseVMs.mockReturnValue({
      data: undefined,
      isLoading: false,
      isError: true,
      refetch: vi.fn(),
    })
    mockCreateVM.mockReturnValue({ mutateAsync: mockMutateAsync, isPending: false })
    mockUseRevokeVM.mockReturnValue({
      mutate: mockRevokeMutate,
      isPending: false,
      variables: undefined,
    })
    mockUseDeleteVM.mockReturnValue({
      mutate: mockDeleteMutate,
      isPending: false,
      variables: undefined,
    })
    mockUseSetVMHost.mockReturnValue({
      mutateAsync: mockSetHostMutateAsync,
      isPending: false,
    })
    render(<VMsSettingsPage />)
    expect(screen.getByText(/Could not load VM registry/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /retry/i })).toBeInTheDocument()
  })

  // -----------------------------------------------------------------------
  // vm_host column + Edit dialog (T10.4.followup-b.1)
  // -----------------------------------------------------------------------

  it('renders the vm_host value when populated', () => {
    setup({
      vms: [vm({ id: 'vm-1', name: 'laptop', vm_host: '192.168.1.50' })],
    })
    const cell = screen.getByTestId('vm-host-value-vm-1')
    expect(cell.textContent).toBe('192.168.1.50')
  })

  it('renders amber "unset" badge when vm_host is empty', () => {
    setup({
      vms: [vm({ id: 'vm-1', name: 'laptop', vm_host: '' })],
    })
    const badge = screen.getByTestId('vm-host-unset-vm-1')
    expect(badge.textContent?.toLowerCase()).toContain('unset')
  })

  it('hides the edit pencil for revoked VMs', () => {
    setup({
      vms: [vm({ id: 'vm-1', enrollment_status: 'revoked', vm_host: '' })],
    })
    expect(screen.queryByTestId('vm-host-edit-vm-1')).toBeNull()
  })

  it('opens edit dialog seeded with current vm_host', () => {
    setup({
      vms: [vm({ id: 'vm-1', vm_host: '10.0.0.5' })],
    })
    fireEvent.click(screen.getByTestId('vm-host-edit-vm-1'))
    expect(screen.getByTestId('vm-host-edit-dialog')).toBeInTheDocument()
    const input = screen.getByTestId('vm-host-input') as HTMLInputElement
    expect(input.value).toBe('10.0.0.5')
  })

  it('validates scheme-prefix client-side before firing mutation', () => {
    setup({
      vms: [vm({ id: 'vm-1', vm_host: '' })],
    })
    fireEvent.click(screen.getByTestId('vm-host-edit-vm-1'))
    const input = screen.getByTestId('vm-host-input') as HTMLInputElement
    fireEvent.change(input, { target: { value: 'http://1.2.3.4' } })
    fireEvent.click(screen.getByTestId('vm-host-save-btn'))
    expect(screen.getByTestId('vm-host-validation-error')).toBeInTheDocument()
    expect(mockSetHostMutateAsync).not.toHaveBeenCalled()
  })

  it('rejects port suffix on bare host/IPv4 (matches state-service rule)', () => {
    setup({
      vms: [vm({ id: 'vm-1', vm_host: '' })],
    })
    fireEvent.click(screen.getByTestId('vm-host-edit-vm-1'))
    fireEvent.change(
      screen.getByTestId('vm-host-input'),
      { target: { value: '192.168.1.50:3000' } },
    )
    fireEvent.click(screen.getByTestId('vm-host-save-btn'))
    const err = screen.getByTestId('vm-host-validation-error')
    expect(err.textContent?.toLowerCase()).toContain('port')
    expect(mockSetHostMutateAsync).not.toHaveBeenCalled()
  })

  it('accepts bracketed IPv6 (colons inside brackets are NOT a port suffix)', async () => {
    mockSetHostMutateAsync.mockResolvedValueOnce({
      ...vm({ id: 'vm-1', vm_host: '[2001:db8::1]' }),
    })
    setup({
      vms: [vm({ id: 'vm-1', vm_host: '' })],
    })
    fireEvent.click(screen.getByTestId('vm-host-edit-vm-1'))
    fireEvent.change(
      screen.getByTestId('vm-host-input'),
      { target: { value: '[2001:db8::1]' } },
    )
    fireEvent.click(screen.getByTestId('vm-host-save-btn'))
    await waitFor(() => expect(mockSetHostMutateAsync).toHaveBeenCalledWith({
      vm_id: 'vm-1', vm_host: '[2001:db8::1]',
    }))
  })

  it('saves trimmed value via mutateAsync + toasts success', async () => {
    mockSetHostMutateAsync.mockResolvedValueOnce({
      ...vm({ id: 'vm-1', vm_host: '192.168.1.50' }),
    })
    setup({
      vms: [vm({ id: 'vm-1', name: 'laptop', vm_host: '' })],
    })
    fireEvent.click(screen.getByTestId('vm-host-edit-vm-1'))
    fireEvent.change(
      screen.getByTestId('vm-host-input'),
      { target: { value: '  192.168.1.50  ' } },
    )
    fireEvent.click(screen.getByTestId('vm-host-save-btn'))
    await waitFor(() => expect(mockSetHostMutateAsync).toHaveBeenCalledWith({
      vm_id: 'vm-1', vm_host: '192.168.1.50',
    }))
    await waitFor(() => expect(mockToastSuccess).toHaveBeenCalled())
    // Clear-message variant fires when value becomes empty.
    expect(mockToastSuccess.mock.calls[0][0]).toContain('Updated')
  })

  it('cleared (empty) save fires mutateAsync with empty string + clear-toast', async () => {
    mockSetHostMutateAsync.mockResolvedValueOnce({
      ...vm({ id: 'vm-1', vm_host: '' }),
    })
    setup({
      vms: [vm({ id: 'vm-1', name: 'laptop', vm_host: '192.168.1.50' })],
    })
    fireEvent.click(screen.getByTestId('vm-host-edit-vm-1'))
    fireEvent.change(
      screen.getByTestId('vm-host-input'),
      { target: { value: '' } },
    )
    fireEvent.click(screen.getByTestId('vm-host-save-btn'))
    await waitFor(() => expect(mockSetHostMutateAsync).toHaveBeenCalledWith({
      vm_id: 'vm-1', vm_host: '',
    }))
    await waitFor(() => expect(mockToastSuccess).toHaveBeenCalled())
    expect(mockToastSuccess.mock.calls[0][0]).toContain('Cleared')
  })

  it('server-side error toasts with backend detail', async () => {
    mockSetHostMutateAsync.mockRejectedValueOnce({
      response: { data: { detail: 'invalid vm_host: too long' } },
    })
    setup({
      vms: [vm({ id: 'vm-1', vm_host: '' })],
    })
    fireEvent.click(screen.getByTestId('vm-host-edit-vm-1'))
    fireEvent.change(
      screen.getByTestId('vm-host-input'),
      { target: { value: 'vm.example' } },
    )
    fireEvent.click(screen.getByTestId('vm-host-save-btn'))
    await waitFor(() => expect(mockToastError).toHaveBeenCalled())
    expect(mockToastError.mock.calls[0][0]).toContain('invalid vm_host: too long')
  })

  // ---- T-VMU: toolkit version + update -------------------------------------

  it('shows "update available" badge + Update button when installed != latest', () => {
    setup({
      vms: [vm({
        id: 'vm-1', enrollment_status: 'online',
        installed_bundle_id: 'bold11111111',
        latest_bundle_id: 'bnew22222222',
      })],
    })
    expect(screen.getByText(/^available$/i)).toBeInTheDocument()
    expect(screen.getByTestId('vm-toolkit-update-vm-1')).toBeInTheDocument()
  })

  it('Update button fires the update mutation', () => {
    setup({
      vms: [vm({
        id: 'vm-1', enrollment_status: 'online',
        installed_bundle_id: 'bold11111111',
        latest_bundle_id: 'bnew22222222',
      })],
    })
    fireEvent.click(screen.getByTestId('vm-toolkit-update-vm-1'))
    expect(mockUpdateMutate).toHaveBeenCalledTimes(1)
    expect(mockUpdateMutate.mock.calls[0][0]).toEqual({ vm_id: 'vm-1' })
  })

  it('shows the badge but no Update button for an OFFLINE VM', () => {
    setup({
      vms: [vm({
        id: 'vm-1', enrollment_status: 'offline',
        installed_bundle_id: 'bold11111111',
        latest_bundle_id: 'bnew22222222',
      })],
    })
    expect(screen.getByText(/^available$/i)).toBeInTheDocument()
    // Offline ⇒ the agent can't receive a dispatch, so no button.
    expect(screen.queryByTestId('vm-toolkit-update-vm-1')).not.toBeInTheDocument()
  })

  it('shows "up to date" and no Update button when installed == latest', () => {
    setup({
      vms: [vm({
        id: 'vm-1', enrollment_status: 'online',
        installed_bundle_id: 'bsame3333333',
        latest_bundle_id: 'bsame3333333',
      })],
    })
    expect(screen.getByText(/up to date/i)).toBeInTheDocument()
    expect(screen.queryByTestId('vm-toolkit-update-vm-1')).not.toBeInTheDocument()
  })

  it('suppresses a stale failure badge once the VM is up to date', () => {
    // A slow update that landed after the workflow gave up: the VM is on the
    // latest bundle yet the row still carries a terminal ``timed_out`` — show
    // only "up to date", not a contradictory failure.
    setup({
      vms: [vm({
        id: 'vm-1', enrollment_status: 'online',
        installed_bundle_id: 'bsame3333333',
        latest_bundle_id: 'bsame3333333',
        update_status: 'timed_out',
      })],
    })
    expect(screen.getByText(/up to date/i)).toBeInTheDocument()
    expect(screen.queryByText(/timed out/i)).not.toBeInTheDocument()
  })

  it('shows "updating" and disables the Update button while in flight', () => {
    setup({
      vms: [vm({
        id: 'vm-1', enrollment_status: 'online',
        installed_bundle_id: 'bold11111111',
        latest_bundle_id: 'bnew22222222',
        update_status: 'updating',
      })],
    })
    expect(screen.getByText(/updating/i)).toBeInTheDocument()
    expect(screen.getByTestId('vm-toolkit-update-vm-1')).toBeDisabled()
  })

  // RN-5.2: the local agent the installation registers on the Council server is updated with
  // AI Council itself, never by a toolkit push — its bundle is not the VM bundle.
  it('marks the Council server and offers it no toolkit update', () => {
    const behind = {
      enrollment_status: 'online' as const,
      installed_bundle_id: 'bold11111111',
      latest_bundle_id: 'bnew22222222',
    }
    setup({
      vms: [
        vm({ id: 'vm-1', name: 'laptop', ...behind }),
        vm({ id: 'vm-2', name: 'council', placement: 'council_host', ...behind }),
      ],
    })
    expect(screen.getByTestId('vm-placement-vm-2')).toHaveTextContent(/AI Council server/)
    expect(screen.queryByTestId('vm-placement-vm-1')).toBeNull()
    // The developer machine still gets its button: the difference is the placement alone.
    expect(screen.getByTestId('vm-toolkit-update-vm-1')).toBeInTheDocument()
    expect(screen.queryByTestId('vm-toolkit-update-vm-2')).toBeNull()
    const note = screen.getByTestId('vm-toolkit-upgrade-note-vm-2')
    expect(note).toHaveTextContent(/updated with AI Council/)
    // The open build installs with its own command and the offline bundle with another: the
    // page names neither, so it reads true on both.
    expect(note.textContent).not.toMatch(/install\.sh/)
    expect(note.getAttribute('title')).not.toMatch(/install\.sh/)
    expect(screen.getByTestId('vm-placement-vm-2').getAttribute('title')).not.toMatch(/install\.sh/)
    expect(screen.getAllByText(/^available$/i)).toHaveLength(1)
  })

  it('surfaces a rolled_back update status', () => {
    setup({
      vms: [vm({
        id: 'vm-1', enrollment_status: 'online',
        installed_bundle_id: 'bold11111111',
        latest_bundle_id: 'bnew22222222',
        update_status: 'rolled_back',
        update_error: 'stream did not open',
      })],
    })
    expect(screen.getByText(/rolled back/i)).toBeInTheDocument()
  })
})


// ADR-120. `GET /vms` marks each row `may_manage` with the same bypasses the per-VM routes apply
// (owner, manager, a `vm:<id>:edit` grant); `Developer VMs · View` shows a member the company's
// whole fleet, and the rows they do not manage stay readable, not operable.
describe('VMsSettingsPage — what the caller may change', () => {
  it('draws a row the caller may not manage without a single control', () => {
    setup({
      vms: [
        vm({
          id: 'vm-9', name: 'teammate-box', enrollment_status: 'online', may_manage: false,
          may_run_tasks: false, installed_bundle_id: 'b-old', latest_bundle_id: 'b-new',
        }),
      ],
    })
    expect(screen.getByText('teammate-box')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^revoke$/i })).toBeNull()
    expect(screen.queryByTestId('vm-host-edit-vm-9')).toBeNull()
    expect(screen.queryByTestId('vm-toolkit-update-vm-9')).toBeNull()
    expect(screen.getByTestId('vm-view-only-vm-9')).toHaveTextContent(/view only/i)
  })

  // RN-D21: a machine open to the caller's company runs their tasks; it is not "view only".
  it('says a machine open to the caller’s company runs their tasks, with no control on it', () => {
    setup({
      canManageAccess: false,
      vms: [vm({ id: 'vm-7', name: 'council server', may_manage: false, may_run_tasks: true })],
    })
    expect(screen.getByTestId('vm-runs-tasks-vm-7')).toHaveTextContent(/runs tasks/i)
    expect(screen.queryByTestId('vm-view-only-vm-7')).toBeNull()
    expect(screen.queryByTestId('vm-access-vm-7')).toBeNull()
    expect(screen.queryByRole('button', { name: /^revoke$/i })).toBeNull()
  })

  // RN-D21: whoever manages a machine chooses the companies it is open to — its owner too, who
  // edits no role grants.
  it('offers Access to the machine’s owner who is not a company manager', () => {
    setup({ canManageAccess: false, vms: [vm({ id: 'vm-3', name: 'my-laptop' })] })
    expect(screen.getByTestId('vm-access-vm-3')).toBeInTheDocument()
  })

  it('keeps the controls on a row the caller manages (control)', () => {
    setup({ vms: [vm({ id: 'vm-1', name: 'laptop', enrollment_status: 'online' })] })
    expect(screen.getByRole('button', { name: /^revoke$/i })).toBeInTheDocument()
    expect(screen.queryByTestId('vm-view-only-vm-1')).toBeNull()
  })

  it('offers enrolling only to a holder of Developer VMs · Edit, and says so', () => {
    setup({ vms: [], canEnrol: false })
    expect(screen.queryByRole('button', { name: /enrol/i })).toBeNull()
    expect(screen.getByRole('note')).toHaveTextContent('Developer VMs · Edit')
  })
})
