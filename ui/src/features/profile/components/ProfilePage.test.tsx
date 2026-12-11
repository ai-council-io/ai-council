import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'

let held: string[] = []
const LIVE = { id: 'k-1', name: 'laptop', key_prefix: 'aic_ab', is_active: true, created_at: null, last_used_at: null }
const REVOKED = { id: 'k-2', name: 'old-laptop', key_prefix: 'aic_cd', is_active: false, created_at: null, last_used_at: null }
let listed = [LIVE, REVOKED]
const CREATED = {
  id: 'k-3', name: 'default', key_prefix: 'aic_ef', raw_key: 'aic_efgh',
  install_command: 'AI_COUNCIL_API_TOKEN=aic_efgh AI_COUNCIL_URL=https://c.example sh -c "$(curl -fsSL https://c.example/install-hooks.sh || echo exit 22)"',
  install_command_windows: "$env:AI_COUNCIL_API_TOKEN='aic_efgh'; $env:AI_COUNCIL_URL='https://c.example'; irm https://c.example/install-hooks.ps1 | iex",
}
const { useApiKeys, mutation, deleteRevoked } = vi.hoisted(() => ({
  useApiKeys: vi.fn((enabled: boolean) => ({
    data: enabled ? { keys: listed } : undefined,
    isLoading: false,
  })),
  mutation: () => ({ mutate: () => {}, isPending: false }),
  deleteRevoked: vi.fn(),
}))

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
// My computers carries its own test (MyComputersSection.test.tsx); here only its place is asked.
vi.mock('./MyComputersSection', () => ({
  MyComputersSection: () => <div data-testid="my-computers-section" />,
}))
vi.mock('@/features/auth/hooks/use-auth', () => ({
  useAuth: () => ({ user: { draft_mode: false }, setToken: vi.fn(), token: 't' }),
}))
vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => ({
    can: (rt: string, feature: string, action: string) => held.includes(`${rt}:${feature}:${action}`),
  }),
}))
vi.mock('../api/use-profile', () => ({
  useProfile: () => ({ data: { name: 'Ann', email: 'ann@example.com', role: 'user' }, isLoading: false }),
  useApiKeys: (enabled: boolean) => useApiKeys(enabled),
  // Creating answers with the key and both install commands, as the gateway does.
  useCreateApiKey: () => ({
    mutate: (_name: string, options?: { onSuccess?: (data: typeof CREATED) => void }) => options?.onSuccess?.(CREATED),
    isPending: false,
  }),
  useRevokeApiKey: mutation,
  useDeleteRevokedApiKeys: () => ({ mutate: deleteRevoked, isPending: false }),
  useRegenerateApiKey: mutation,
  useToggleDraftMode: mutation,
  useChangePassword: mutation,
  useContextDelivery: () => ({
    data: {
      rules_per_prompt: null, rulebook_at_start: null, file_conventions: null,
      file_knowledge: null, session_total: null,
    },
    isLoading: false,
    error: null,
  }),
  useSetContextDelivery: mutation,
}))

import ProfilePage from './ProfilePage'

// ADR-120, the owner's decision: Profile · View lists one's API keys, Profile · Edit creates,
// regenerates and revokes them and switches draft mode; one's password is never refused.
describe('ProfilePage by grant', () => {
  beforeEach(() => {
    held = []
    listed = [LIVE, REVOKED]
    useApiKeys.mockClear()
    deleteRevoked.mockClear()
  })

  it('without Profile · View asks for no keys and says which grant shows them', () => {
    render(<ProfilePage />)
    expect(useApiKeys).toHaveBeenLastCalledWith(false)
    expect(screen.queryByText('laptop')).toBeNull()
    expect(screen.getByTestId('api-keys-note')).toHaveTextContent('Profile · View')
    // One's own password is never refused.
    expect(screen.getByText('Change Password')).toBeInTheDocument()
    expect(screen.getByLabelText('Toggle draft mode')).toBeDisabled()
  })

  it('with Profile · View lists the keys and offers no change', () => {
    held = ['settings:profile:view']
    render(<ProfilePage />)
    expect(screen.getByText('laptop')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Create Key/ })).toBeNull()
    expect(screen.queryByRole('button', { name: /Regenerate/ })).toBeNull()
    expect(screen.queryByTitle('Revoke laptop')).toBeNull()
    expect(screen.getByTestId('api-keys-note')).toHaveTextContent('Profile · Edit')
  })

  it('with both manages the keys and draft mode', () => {
    held = ['settings:profile:view', 'settings:profile:edit']
    render(<ProfilePage />)
    expect(screen.getByRole('button', { name: /Create Key/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Regenerate/ })).toBeInTheDocument()
    expect(screen.getByTitle('Revoke laptop')).toBeInTheDocument()
    expect(screen.getByLabelText('Toggle draft mode')).not.toBeDisabled()
    expect(screen.queryByTestId('api-keys-note')).toBeNull()
  })

  it('a new key shows the install command for Linux and macOS and the one for Windows', () => {
    held = ['settings:profile:view', 'settings:profile:edit']
    render(<ProfilePage />)
    fireEvent.click(screen.getByRole('button', { name: /Create Key/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(screen.getByText(CREATED.install_command)).toBeInTheDocument()
    expect(screen.getByText(CREATED.install_command_windows)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Copy the Linux and macOS (Terminal) command' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Copy the Windows (PowerShell) command' })).toBeInTheDocument()
  })
})

// The owner, 2026-11-13: revoked keys piled up under the live ones. They stay reachable, folded away,
// and the person may delete them for good.
describe('ProfilePage revoked keys', () => {
  beforeEach(() => {
    listed = [LIVE, REVOKED]
    deleteRevoked.mockClear()
  })

  it('lists live keys and folds the revoked ones away until asked', () => {
    held = ['settings:profile:view']
    render(<ProfilePage />)
    expect(screen.getByText('laptop')).toBeInTheDocument()
    expect(screen.queryByText('old-laptop')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: /Revoked keys \(1\)/ }))

    expect(screen.getByText('old-laptop')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Delete revoked keys/ })).toBeNull()
  })

  it('deletes the revoked keys only after the person confirms', () => {
    held = ['settings:profile:view', 'settings:profile:edit']
    render(<ProfilePage />)
    fireEvent.click(screen.getByRole('button', { name: /Revoked keys \(1\)/ }))
    fireEvent.click(screen.getByRole('button', { name: /Delete revoked keys/ }))
    expect(deleteRevoked).not.toHaveBeenCalled()

    const dialog = screen.getByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /^Delete$/ }))

    expect(deleteRevoked).toHaveBeenCalledTimes(1)
  })

  it('says no key is live when only revoked ones remain', () => {
    held = ['settings:profile:view']
    listed = [REVOKED]
    render(<ProfilePage />)
    expect(screen.getByText(/No active API keys/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Revoked keys \(1\)/ })).toBeInTheDocument()
  })

  it('offers no fold when nothing was revoked', () => {
    held = ['settings:profile:view']
    listed = [LIVE]
    render(<ProfilePage />)
    expect(screen.queryByRole('button', { name: /Revoked keys/ })).toBeNull()
  })
})
