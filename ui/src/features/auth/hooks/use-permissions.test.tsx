import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

const { mockedGet } = vi.hoisted(() => ({ mockedGet: vi.fn() }))

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: mockedGet },
}))

vi.mock('@/features/auth/hooks/use-auth', () => ({
  useAuth: () => ({ isAuthenticated: true }),
}))

import { usePermissions, type MePermissions } from './use-permissions'

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

// The fields of `GET /auth/me/permissions` (`MePermissionsResponse`), every one of them.
function respond(overrides: Partial<MePermissions>) {
  const body: MePermissions = {
    user_id: 'user-1',
    company_id: 'co-1',
    is_platform_admin: false,
    is_company_manager: false,
    access_enabled: true,
    permissions: [],
    ...overrides,
  }
  mockedGet.mockResolvedValue({ data: body })
}

async function loaded() {
  const hook = renderHook(() => usePermissions(), { wrapper })
  await waitFor(() => expect(hook.result.current.userId).toBe('user-1'))
  return hook.result
}

describe('usePermissions', () => {
  it('answers from the grant lattice, a deny winning over an allow', async () => {
    respond({
      permissions: [
        { resource_type: 'project_feature', scope_id: '*', feature: 'chat', action: 'view', allow: true },
        { resource_type: 'project_feature', scope_id: 'p-2', feature: 'chat', action: 'view', allow: false },
      ],
    })
    const result = await loaded()
    expect(result.current.can('project_feature', 'chat', 'view', 'p-1')).toBe(true)
    expect(result.current.can('project_feature', 'chat', 'view', 'p-2')).toBe(false)
    expect(result.current.can('project_feature', 'chat', 'edit', 'p-1')).toBe(false)
  })

  it('lets a company manager through everything', async () => {
    respond({ is_company_manager: true })
    const result = await loaded()
    expect(result.current.can('settings', 'user_management', 'edit')).toBe(true)
    expect(result.current.accessEnabled).toBe(true)
  })

  // ADR-120. The server refuses a removed member or a suspended company before any bypass
  // (`permission_cache.check`); the mirror must too, whatever else the payload carries.
  it('refuses everything to a frozen member', async () => {
    respond({
      access_enabled: false,
      is_company_manager: true,
      permissions: [
        { resource_type: 'settings', scope_id: '', feature: 'vms', action: 'view', allow: true },
      ],
    })
    const result = await loaded()
    expect(result.current.accessEnabled).toBe(false)
    expect(result.current.can('settings', 'vms', 'view')).toBe(false)
  })
})
