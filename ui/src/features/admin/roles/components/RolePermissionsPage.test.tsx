import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router'
import { AxiosError, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios'

// The two reads the matrix is drawn from go through the REAL hooks; only the
// transport is replaced, answered per URL.
type Answer = () => Promise<{ data: unknown }>
let answers: Record<string, Answer> = {}
const mockGet = vi.fn((url: string) => (answers[url] ?? ok({}))())

vi.mock('@/lib/api-client', () => ({
  apiClient: {
    get: (url: string) => mockGet(url),
    put: vi.fn(),
    delete: vi.fn(),
  },
}))
vi.mock('@/features/companies/api/use-companies', () => ({
  useCompanies: () => ({
    data: {
      active_company_id: 'co-1',
      companies: [
        { id: 'co-1', name: 'Acme', slug: 'acme', is_company_manager: true, member_status: 'active' },
      ],
    },
  }),
}))
vi.mock('@/features/companies/api/use-company-members', () => ({
  useCompanyMembers: () => ({ data: { members: [] } }),
}))
// Who is looking: the page's own question, answered per test (ADR-120).
let mockAccess = { canView: true, canEdit: true, isManager: true }
vi.mock('@/features/admin/access/lib/use-company-administration', () => ({
  useCompanyAdministration: () => () => mockAccess,
}))

import { defaultQueryOptions } from '@/lib/query-client'
import RolePermissionsPage from './RolePermissionsPage'

function ok(data: unknown): Answer {
  return () => Promise.resolve({ data })
}

// The shape api-gateway rejects with: `routes/admin_roles.py::_verify_role_in_company`
// raises HTTPException(404, detail="Role not found") for a role the company does not
// hold, and `_http` forwards authz-service's own message for everything else.
function rejectedWith(status: number, detail: string): Answer {
  const response = {
    status,
    statusText: '',
    headers: {},
    config: { headers: {} } as InternalAxiosRequestConfig,
    data: { detail },
  } as AxiosResponse
  return () =>
    Promise.reject(
      new AxiosError(`Request failed with status code ${status}`, 'ERR_BAD_REQUEST', undefined, undefined, response),
    )
}

function never(): Answer {
  return () => new Promise(() => {})
}

const EDITORS = {
  id: 'r-1',
  company_id: 'co-1',
  name: 'Editors',
  description: '',
  is_system: false,
  project_id: '',
}

// Rendered under the app's OWN query defaults: a client built here with the
// library's would retry nothing, and the page would answer a 404 at once in the
// test while the deployed one held a spinner through three retries (measured
// live 2026-09-21, before `retryWhileTheAnswerCanChange` stopped repeating 4xx).
function renderPage({ instantRetries = false }: { instantRetries?: boolean } = {}) {
  const queryClient = new QueryClient({
    defaultOptions: {
      ...defaultQueryOptions,
      queries: { ...defaultQueryOptions.queries, ...(instantRetries ? { retryDelay: 0 } : {}) },
    },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/admin/roles/r-1']}>
        <Routes>
          <Route path="/admin/roles/:roleId" element={<RolePermissionsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

function matrixCells() {
  return screen.queryAllByRole('button', { name: /^(Allow|Deny|Not set)$/ })
}

beforeEach(() => {
  answers = {}
  mockGet.mockClear()
  mockAccess = { canView: true, canEdit: true, isManager: true }
})

describe('RolePermissionsPage', () => {
  it("draws the role's grants when both reads succeed (control)", async () => {
    answers = {
      '/admin/roles': ok({ roles: [EDITORS] }),
      '/admin/roles/r-1/permissions': ok({
        permissions: [
          { resource_type: 'project_feature', scope_id: '*', feature: 'graph', action: 'view', effect: 1 },
        ],
      }),
    }
    renderPage()

    const row = (await screen.findByText('Graph & Branches')).closest('tr')
    expect(row).not.toBeNull()
    expect(within(row as HTMLElement).getAllByRole('button').map((b) => b.getAttribute('aria-label'))).toEqual([
      'Allow',
      'Not set',
    ])
    expect(screen.getByRole('heading', { name: 'Editors' })).toBeInTheDocument()
  })

  it('reports a role this company does not hold instead of drawing it as a role with no grants', async () => {
    answers = {
      '/admin/roles': ok({ roles: [] }),
      '/admin/roles/r-1/permissions': rejectedWith(404, 'Role not found'),
    }
    renderPage()

    // Under the app's retry policy: answered on the first 404, not after the backoff.
    expect(await screen.findByRole('heading', { name: 'Role not found' })).toBeInTheDocument()
    expect(mockGet.mock.calls.filter(([url]) => url === '/admin/roles/r-1/permissions')).toHaveLength(1)
    // The scope is the one fact that explains the screen: a role id is only
    // meaningful inside a company, and the page read this one.
    expect(screen.getByText(/Acme/)).toBeInTheDocument()
    expect(matrixCells()).toHaveLength(0)
    expect(screen.getByRole('link', { name: /Users & Access/ })).toHaveAttribute('href', '/admin/access')
  })

  it('believes the 404 over a role list that still names the role', async () => {
    // The two reads are separate requests: a role deleted between them is in the
    // list and gone from the grants endpoint. The 404 is the later, and the only
    // one that speaks for the grants the cells would claim.
    answers = {
      '/admin/roles': ok({ roles: [EDITORS] }),
      '/admin/roles/r-1/permissions': rejectedWith(404, 'Role not found'),
    }
    renderPage()

    expect(await screen.findByRole('heading', { name: 'Role not found' })).toBeInTheDocument()
    expect(matrixCells()).toHaveLength(0)
  })

  it('does not present a failed read of the grants as a role that holds none', async () => {
    answers = {
      '/admin/roles': ok({ roles: [EDITORS] }),
      '/admin/roles/r-1/permissions': rejectedWith(503, 'authz-service is unavailable'),
    }
    // A 503 IS retried by the app's policy — only the 404 is exempt. The backoff
    // between the attempts is not under test, so it is zero here.
    renderPage({ instantRetries: true })

    expect(await screen.findByText(/authz-service is unavailable/)).toBeInTheDocument()
    expect(mockGet.mock.calls.filter(([url]) => url === '/admin/roles/r-1/permissions')).toHaveLength(4)
    expect(matrixCells()).toHaveLength(0)
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
  })

  it('draws no Edit cell for a feature nothing can be given to change, and says why', async () => {
    // ADR-120: the server issues no `settings:license:edit`, so a cell for it would
    // write a row that authorises nothing. The View cell beside it stays a real one.
    answers = {
      '/admin/roles': ok({ roles: [EDITORS] }),
      '/admin/roles/r-1/permissions': ok({
        permissions: [
          { resource_type: 'settings', scope_id: '', feature: 'license', action: 'view', effect: 1 },
        ],
      }),
    }
    renderPage()

    const row = (await screen.findByText('License')).closest('tr') as HTMLElement
    expect(within(row).getAllByRole('button').map((b) => b.getAttribute('aria-label'))).toEqual(['Allow'])
    const absent = within(row).getByLabelText(/^No grant here: /)
    expect(absent.tagName).not.toBe('BUTTON')
    expect(absent).toHaveAttribute('title', 'Installation-wide — only the platform admin changes it')
    // Control: a row with both cells still draws both.
    const vms = screen.getByText('Developer VMs').closest('tr') as HTMLElement
    expect(within(vms).getAllByRole('button')).toHaveLength(2)
    expect(within(vms).queryByLabelText(/^No grant here: /)).toBeNull()
  })

  it('offers no cell to click before it knows whether the role is a system role', async () => {
    // Full Access is read-only because the ROLE says is_system; until the role
    // list answers, the page cannot know that, and a live cell there is a write
    // the server will refuse.
    answers = {
      '/admin/roles': never(),
      '/admin/roles/r-1/permissions': ok({ permissions: [] }),
    }
    renderPage()

    await waitFor(() => expect(mockGet).toHaveBeenCalledWith('/admin/roles/r-1/permissions'))
    // Let the resolved read settle into the query before looking.
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(matrixCells()).toHaveLength(0)
  })
})

// The open build edits no role (OC-D20): a role of the company's own, left in the data by an
// earlier build, is shown as it is and changed by nothing — for an editor as for a reader. The
// paid build's matrix editing is tested with it.
describe('RolePermissionsPage in the open build', () => {
  for (const access of [
    { canView: true, canEdit: true, isManager: true },
    { canView: true, canEdit: false, isManager: false },
  ]) {
    it(`shows a role's grants and offers nothing to change (canEdit=${access.canEdit})`, async () => {
      mockAccess = access
      answers = {
        '/admin/roles': ok({ roles: [EDITORS] }),
        '/admin/roles/r-1/permissions': ok({
          permissions: [
            { resource_type: 'project_feature', scope_id: '*', feature: 'graph', action: 'view', effect: 1 },
          ],
        }),
      }
      renderPage()

      const row = (await screen.findByText('Graph & Branches')).closest('tr') as HTMLElement
      expect(within(row).getAllByRole('button').map((b) => b.getAttribute('aria-label'))).toEqual(['Allow', 'Not set'])
      expect(matrixCells().every((b) => (b as HTMLButtonElement).disabled)).toBe(true)
      expect(screen.queryByText(/click a cell/i)).toBeNull()
      expect(screen.queryByRole('note')).toBeNull()
      // OC-10.2: one who could change grants in the paid build hears where that is; a reader does not.
      const hint = screen.queryByText(/Available in AI Council Enterprise: Custom roles\./)
      if (access.canEdit) expect(hint).toBeInTheDocument()
      else expect(hint).toBeNull()
    })
  }
})

describe('RolePermissionsPage for a reader (ADR-120)', () => {

  it('warns, on the row that grants it, what User Management · Edit hands out', async () => {
    answers = {
      '/admin/roles': ok({ roles: [EDITORS] }),
      '/admin/roles/r-1/permissions': ok({ permissions: [] }),
    }
    renderPage()
    const row = (await screen.findByText('User Management')).closest('tr') as HTMLElement
    expect(row).toHaveTextContent(/give themselves any role/i)
  })
})
