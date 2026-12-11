import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router'
import { TooltipProvider } from '@/components/ui/tooltip'
import type { ReactNode } from 'react'
import type { KnowledgeDetail, KnowledgeItem, KnowledgeListResponse } from '@/types/api'

/**
 * A selected entry is a LINK (`/knowledge/<type>/<id>`), not page state.
 *
 * The product promise this file holds: the address names what is open, a link opens it on a cold
 * load even when the listing does not hold that entry, and a refusal is said out loud rather than
 * left as an empty panel. The path carries the entry's own identity — `<project>::knowledge/…`
 * with the project already in the route — so nothing has to be percent-encoded; the old
 * `?entry=<fqn>` form still opens and is redirected to the path.
 *
 * The router here is REAL (`MemoryRouter`), unlike the neighbouring page tests: the behaviour
 * under test is the page's writing to and reading from the address, and a no-op setter would
 * prove the test's own belief instead.
 */

const A = 'p1::knowledge/note/a'
const B = 'p1::knowledge/decision/b'
const GONE = 'p1::knowledge/note/gone'
const BASE = '/projects/p1/knowledge'
const PATH_A = `${BASE}/note/a`
const PATH_B = `${BASE}/decision/b`
const PATH_GONE = `${BASE}/note/gone`

/** What the listing answers with; each test sets its own world. */
const world: { entries: KnowledgeItem[] } = { entries: [] }

function item(fqn: string, title: string): KnowledgeItem {
  return {
    fqn, type: 'note', title, format: 'markdown', tags: [], authors: [], linked_count: 0,
    created_at: null, updated_at: null, deleted_at: null,
  } as KnowledgeItem
}

function detail(fqn: string): KnowledgeDetail {
  return {
    fqn, type: 'note', title: fqn === A ? 'Entry A' : 'Entry B', content: 'body',
    format: 'markdown', tags: [], affected_patterns: [], created_at: null, updated_at: null,
  }
}

const noopMutation = () => ({ mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false })

vi.mock('../api/use-knowledge', () => ({
  useKnowledgePages: (): ReturnType<typeof pages> => pages(),
  useKnowledgeDetail: (_p: string | undefined, fqn: string | null) => {
    if (fqn === GONE) {
      // What the gateway sends for an address it does not hold: the server's own sentence.
      return { data: undefined, isLoading: false, error: new Error(`Knowledge entry not found: ${fqn}`) }
    }
    return { data: fqn ? detail(fqn) : undefined, isLoading: false, error: null }
  },
  useMyDrafts: () => ({ data: undefined }),
  EVERY_BRANCH: '*',
  useCreateKnowledge: noopMutation,
  useDeleteKnowledge: noopMutation,
  useUpdateKnowledge: noopMutation,
  useRestoreKnowledge: noopMutation,
  useRevalidateKnowledge: noopMutation,
  useApproveKnowledge: noopMutation,
}))

function pages() {
  const entries = world.entries
  const first: KnowledgeListResponse = {
    entries, total: entries.length, base_total: entries.length, by_type: { note: entries.length },
  }
  return {
    first, entries, isLoading: false, isRefreshing: false,
    hasMore: false, isLoadingMore: false, loadMore: vi.fn(),
  }
}

// Panels with their own data hooks — each drags in a second query client's worth of mocking for
// nothing this file asserts.
vi.mock('@/features/branches/components/BranchPicker', () => ({ BranchPicker: () => null }))
vi.mock('./SeedPanel', () => ({ SeedPanel: () => null }))
vi.mock('./CreateKnowledgeDialog', () => ({ CreateKnowledgeDialog: () => null }))
vi.mock('./RequirementCoveragePanel', () => ({ RequirementCoveragePanel: () => null }))
vi.mock('@/features/telemetry/components/MostReadKnowledgePanel', () => ({
  MostReadKnowledgePanel: () => null,
}))
vi.mock('@/features/transfer/components/CopyToProjectDialog', () => ({
  CopyToProjectDialog: () => null,
}))

const { KnowledgePage } = await import('./KnowledgePage')

/**
 * The address as the browser has it — the thing a person copies into a chat. The path is split
 * into `<type>/<id>`; a query parameter is NOT part of the entry's address any more.
 */
function Address() {
  const location = useLocation()
  const rest = location.pathname.startsWith(`${BASE}/`)
    ? location.pathname.slice(BASE.length + 1)
    : ''
  const [type, id] = rest.split('/')
  return (
    <div
      data-testid="address"
      data-type={type ? decodeURIComponent(type) : ''}
      data-entry={id ? decodeURIComponent(id) : ''}
    >
      {location.pathname}
      {location.search}
    </div>
  )
}

/** Navigation the way a teammate's link arrives: the SAME page, a different address. */
function OtherLinks() {
  const navigate = useNavigate()
  return (
    <>
      <button type="button" onClick={() => navigate(PATH_A)}>
        open-a
      </button>
      <button type="button" onClick={() => navigate(PATH_B)}>
        open-b
      </button>
    </>
  )
}

function draw(initial: string = BASE) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrap = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>
      <TooltipProvider>{children}</TooltipProvider>
    </QueryClientProvider>
  )
  return render(
    <MemoryRouter initialEntries={[initial]}>
      <Routes>
        <Route
          path="/projects/:id/knowledge/:entryType?/:entryId?"
          element={
            <>
              <KnowledgePage />
              <Address />
              <OtherLinks />
            </>
          }
        />
      </Routes>
    </MemoryRouter>,
    { wrapper: wrap },
  )
}

function addressEntry(): string | null {
  return screen.getByTestId('address').getAttribute('data-entry') || null
}

function addressType(): string | null {
  return screen.getByTestId('address').getAttribute('data-type') || null
}

function panel(): HTMLElement {
  return screen.getByTestId('knowledge-detail')
}

describe('KnowledgePage — the selected entry is a link', () => {
  beforeEach(() => {
    world.entries = [item(A, 'Entry A'), item(B, 'Entry B')]
  })

  it('writes the clicked entry into the path and keeps the other parameters', async () => {
    draw(`${BASE}?view=wide`)
    fireEvent.click(screen.getByText('Entry A'))
    await waitFor(() => expect(addressEntry()).toBe('a'))
    expect(addressType()).toBe('note')
    expect(screen.getByTestId('address')).toHaveTextContent('view=wide')
    // The project appears once, in the route; the id is not percent-encoded into a query value.
    expect(screen.getByTestId('address')).toHaveTextContent(PATH_A)
    expect(screen.getByTestId('address')).not.toHaveTextContent('entry=')
    expect(within(panel()).getByText('Entry A')).toBeInTheDocument()
  })

  it('opens the entry a cold link names (control: this already worked)', () => {
    draw(PATH_B)
    expect(within(panel()).getByText('Entry B')).toBeInTheDocument()
    expect(addressType()).toBe('decision')
  })

  it('opens a linked entry the loaded listing does not hold', () => {
    // The listing a reader sees may hold nothing: another branch, a filter, a page not loaded
    // yet. The detail read is by address, so the link must still open it.
    world.entries = []
    draw(PATH_B)
    expect(within(panel()).getByText('Entry B')).toBeInTheDocument()
  })

  it('removes the entry from the path when the panel is closed', async () => {
    draw(PATH_B)
    fireEvent.click(screen.getByRole('button', { name: 'Close panel' }))
    await waitFor(() => expect(addressEntry()).toBeNull())
    expect(screen.getByTestId('address')).toHaveTextContent(/^\/projects\/p1\/knowledge$/)
    expect(screen.queryByTestId('knowledge-detail')).not.toBeInTheDocument()
  })

  it('switches the panel when another link arrives on the same page', async () => {
    draw(PATH_B)
    expect(within(panel()).getByText('Entry B')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'open-a' }))
    await waitFor(() => expect(within(panel()).getByText('Entry A')).toBeInTheDocument())
    expect(addressEntry()).toBe('a')
    expect(addressType()).toBe('note')
  })

  it('redirects an old ?entry= link to the entry path, keeping its other parameters', async () => {
    draw(`${BASE}?entry=${encodeURIComponent(B)}&view=wide`)
    await waitFor(() => expect(addressEntry()).toBe('b'))
    expect(addressType()).toBe('decision')
    expect(screen.getByTestId('address')).toHaveTextContent(`${PATH_B}?view=wide`)
    expect(screen.getByTestId('address')).not.toHaveTextContent('entry=')
    expect(within(panel()).getByText('Entry B')).toBeInTheDocument()
  })

  it('says the server refused the address instead of leaving an empty panel', () => {
    draw(PATH_GONE)
    expect(within(panel()).getByText(`Knowledge entry not found: ${GONE}`)).toBeInTheDocument()
  })
})
