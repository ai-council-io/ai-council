import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

// vi.mock must hoist above the import of `use-companies.ts`.
const { mockedGet } = vi.hoisted(() => ({ mockedGet: vi.fn() }))

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: mockedGet, post: vi.fn() },
}))

vi.mock('@/features/auth/hooks/use-auth', () => ({
  useAuth: () => ({ isAuthenticated: true, setToken: vi.fn() }),
}))

import { useActiveCompany, type CompaniesResponse } from './use-companies'

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

function respond(data: CompaniesResponse) {
  mockedGet.mockResolvedValue({ data })
}

const company = (id: string, name: string) => ({
  id,
  name,
  slug: '',
  is_company_manager: false,
  member_status: 'active',
})

describe('useActiveCompany', () => {
  it('names the company the token is scoped to', async () => {
    respond({
      companies: [company('c-1', 'Acme Corp'), company('c-2', 'Default Company')],
      active_company_id: 'c-2',
    })
    const { result } = renderHook(() => useActiveCompany(), { wrapper })
    await waitFor(() => expect(result.current.name).toBe('Default Company'))
  })

  it('reports canSwitch only when there is somewhere else to go', async () => {
    respond({ companies: [company('c-1', 'Acme Corp')], active_company_id: 'c-1' })
    const { result } = renderHook(() => useActiveCompany(), { wrapper })
    await waitFor(() => expect(result.current.name).toBe('Acme Corp'))
    // One membership: the scope is never in question, so pages keep plain copy.
    expect(result.current.canSwitch).toBe(false)
  })

  it('is quiet before the companies query resolves', () => {
    mockedGet.mockReturnValue(new Promise(() => {}))
    const { result } = renderHook(() => useActiveCompany(), { wrapper })
    // No name to show yet, and nothing to offer — an empty state must not
    // flash "No VMs in " with a blank company.
    expect(result.current.name).toBe('')
    expect(result.current.canSwitch).toBe(false)
  })

  it('falls back to the first company when the active id is unknown', async () => {
    // Defensive: a token minted before a membership changed. Better to name
    // *a* company than to render a blank scope.
    respond({
      companies: [company('c-1', 'Acme Corp')],
      active_company_id: 'c-gone',
    })
    const { result } = renderHook(() => useActiveCompany(), { wrapper })
    await waitFor(() => expect(result.current.name).toBe('Acme Corp'))
  })
})
