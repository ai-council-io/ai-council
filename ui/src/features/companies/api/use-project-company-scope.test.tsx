import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import type { ReactElement } from 'react'
import { MemoryRouter, Route, Routes, useLocation, useParams } from 'react-router'
import { describe, expect, it, vi } from 'vitest'

// vi.mock must hoist above the import of the hook under test. Only the HTTP
// boundary is mocked: the query, the router and the redirect are the real ones.
const { mockedGet } = vi.hoisted(() => ({ mockedGet: vi.fn() }))

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: mockedGet, post: vi.fn() },
}))

vi.mock('@/features/auth/hooks/use-auth', () => ({
  useAuth: () => ({ isAuthenticated: true, setToken: vi.fn() }),
}))

import {
  isOutsideActiveCompany,
  useProjectCompanyScope,
} from './use-project-company-scope'

const company = (id: string, name: string) => ({
  id,
  name,
  slug: '',
  is_company_manager: false,
  member_status: 'active',
})

/** The caller's token is minted for `activeCompanyId`. */
function respond(activeCompanyId: string) {
  mockedGet.mockResolvedValue({
    data: {
      companies: [company('c-1', 'Acme Corp'), company('c-2', 'Default Company')],
      active_company_id: activeCompanyId,
    },
  })
}

function renderAt(entry: string, routes: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>{routes}</MemoryRouter>
    </QueryClientProvider>,
  )
}

function ProjectPage({ projectCompanyId }: { projectCompanyId?: string | null }) {
  const { id } = useParams<{ id: string }>()
  useProjectCompanyScope(id, projectCompanyId)
  const location = useLocation()
  return <div data-testid="project-page">{location.pathname}</div>
}

const selection = <div data-testid="project-selection">Projects</div>

describe('useProjectCompanyScope', () => {
  it('leaves a project of another company for the project selection', async () => {
    respond('c-2')
    renderAt(
      '/projects/p1/knowledge',
      <Routes>
        <Route path="/projects/:id/*" element={<ProjectPage projectCompanyId="c-1" />} />
        <Route path="/" element={selection} />
      </Routes>,
    )
    expect(await screen.findByTestId('project-selection')).toBeTruthy()
  })

  it('keeps a project of the active company open', async () => {
    respond('c-2')
    renderAt(
      '/projects/p1',
      <Routes>
        <Route path="/projects/:id/*" element={<ProjectPage projectCompanyId="c-2" />} />
        <Route path="/" element={selection} />
      </Routes>,
    )
    const page = await screen.findByTestId('project-page')
    expect(page.textContent).toBe('/projects/p1')
  })

  it('does not move the reader while the companies query is still resolving', async () => {
    mockedGet.mockReturnValue(new Promise(() => {}))
    renderAt(
      '/projects/p1',
      <Routes>
        <Route path="/projects/:id/*" element={<ProjectPage projectCompanyId="c-1" />} />
        <Route path="/" element={selection} />
      </Routes>,
    )
    await waitFor(() => expect(screen.getByTestId('project-page')).toBeTruthy())
    expect(screen.queryByTestId('project-selection')).toBeNull()
  })

  it('does not move the reader when the project carries no company', async () => {
    // A row written before the ADR-121 backfill: absent is unknown, never "elsewhere".
    respond('c-2')
    renderAt(
      '/projects/p1',
      <Routes>
        <Route path="/projects/:id/*" element={<ProjectPage projectCompanyId={null} />} />
        <Route path="/" element={selection} />
      </Routes>,
    )
    const page = await screen.findByTestId('project-page')
    expect(page.textContent).toBe('/projects/p1')
  })

  it('reports a remembered project of another company without touching the address', async () => {
    // The sidebar keeps the last project; on a non-project screen there is no
    // address to leave, so the caller only needs the fact.
    respond('c-2')
    function Remembered() {
      const outside = useProjectCompanyScope(undefined, 'c-1')
      return <div data-testid="elsewhere" data-outside={String(outside)} />
    }
    renderAt(
      '/telemetry',
      <Routes>
        <Route path="/telemetry" element={<Remembered />} />
        <Route path="/" element={selection} />
      </Routes>,
    )
    await waitFor(() =>
      expect(screen.getByTestId('elsewhere').getAttribute('data-outside')).toBe('true'),
    )
    expect(screen.queryByTestId('project-selection')).toBeNull()
  })
})

describe('isOutsideActiveCompany', () => {
  it('is true only when both sides are known and differ', () => {
    expect(isOutsideActiveCompany('c-1', 'c-2')).toBe(true)
    expect(isOutsideActiveCompany('c-1', 'c-1')).toBe(false)
    expect(isOutsideActiveCompany('', 'c-2')).toBe(false)
    expect(isOutsideActiveCompany(null, 'c-2')).toBe(false)
    expect(isOutsideActiveCompany('c-1', '')).toBe(false)
    expect(isOutsideActiveCompany(undefined, undefined)).toBe(false)
  })
})
