import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router'
import { TooltipProvider } from '@/components/ui/tooltip'
import type { ReactNode } from 'react'
import type { KnowledgeDetail, KnowledgeItem, KnowledgeListResponse } from '@/types/api'

/**
 * On a phone the Knowledge page holds one pane at a time (KR-43).
 *
 * What this file CANNOT show, first: jsdom applies no media queries, so "below `lg` the header is
 * gone" is asserted here as the classes that say it, per state — the insurance that the right
 * element carries the right class when an entry is open or not. That a person on a 375 px screen
 * can read the entry and get back is proven by the Playwright leg `Knowledge — the phone opens an
 * entry from the list and returns` (`ui/e2e/mobile.spec.ts`), not here.
 *
 * Everything stays mounted on purpose: the list and the header are hidden by class, never
 * unmounted, so opening an entry does not redraw the cards or re-read the listing (ADR-203).
 */

const A = 'p1::knowledge/note/a'
const BASE = '/projects/p1/knowledge'
const PATH_A = `${BASE}/note/a`

const world: { entries: KnowledgeItem[]; asked?: { onlyLineUnmeasured?: boolean } } = { entries: [] }

function item(fqn: string, title: string): KnowledgeItem {
  return {
    fqn, type: 'note', title, format: 'markdown', tags: [], authors: [], linked_count: 0,
    created_at: null, updated_at: null, deleted_at: null,
  } as KnowledgeItem
}

function detail(fqn: string): KnowledgeDetail {
  return {
    fqn, type: 'note', title: 'Entry A', content: 'The body of entry A.',
    format: 'markdown', tags: [], affected_patterns: [], created_at: null, updated_at: null,
  }
}

const noopMutation = () => ({ mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false })

vi.mock('../api/use-knowledge', () => ({
  useKnowledgePages: (_p: string | undefined, q: { onlyLineUnmeasured?: boolean }): ReturnType<typeof pages> => {
    world.asked = q
    return pages()
  },
  useKnowledgeDetail: (_p: string | undefined, fqn: string | null) => ({
    data: fqn ? detail(fqn) : undefined, isLoading: false, error: null,
  }),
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

vi.mock('@/features/branches/components/BranchPicker', () => ({ BranchPicker: () => null }))
vi.mock('./SeedPanel', () => ({ SeedPanel: () => null }))
vi.mock('./CreateKnowledgeDialog', () => ({ CreateKnowledgeDialog: () => null }))
// The two panels draw a marker and count their mounts: folding the filters must not unmount them.
const mounts = vi.hoisted(() => ({ mostRead: 0, requirements: 0 }))
vi.mock('./RequirementCoveragePanel', async () => {
  const { useEffect } = await import('react')
  return {
    RequirementCoveragePanel: () => {
      useEffect(() => {
        mounts.requirements += 1
      }, [])
      return <div data-testid="requirements-panel" />
    },
  }
})
vi.mock('@/features/telemetry/components/MostReadKnowledgePanel', async () => {
  const { useEffect } = await import('react')
  return {
    MostReadKnowledgePanel: () => {
      useEffect(() => {
        mounts.mostRead += 1
      }, [])
      return <div data-testid="most-read-panel" />
    },
  }
})
vi.mock('@/features/transfer/components/CopyToProjectDialog', () => ({
  CopyToProjectDialog: () => null,
}))

const { KnowledgePage } = await import('./KnowledgePage')

function Address() {
  const location = useLocation()
  return <div data-testid="address">{location.pathname}</div>
}

function draw(initial: string) {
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
            </>
          }
        />
      </Routes>
    </MemoryRouter>,
    { wrapper: wrap },
  )
}

const header = () => screen.getByTestId('knowledge-header')
const list = () => screen.getByTestId('knowledge-list')
const back = () => screen.queryByRole('button', { name: 'Back to entries' })

/** Hidden below `lg`, shown from it: the phone does not draw it, the desktop does. */
function phoneHidesIt(el: HTMLElement) {
  expect(el.className).toMatch(/(^|\s)hidden(\s|$)/)
  expect(el.className).toMatch(/(^|\s)lg:(block|flex)(\s|$)/)
}

describe('KnowledgePage on a phone — one pane at a time', () => {
  beforeEach(() => {
    world.entries = [item(A, 'Entry A')]
  })

  it('with nothing open, the list and its header take the screen and nothing offers a way back', () => {
    draw(BASE)
    expect(header().className).not.toMatch(/(^|\s)hidden(\s|$)/)
    expect(list().className).not.toMatch(/(^|\s)hidden(\s|$)/)
    expect(screen.getByRole('heading', { level: 1, name: 'Knowledge' })).toBeInTheDocument()
    expect(back()).toBeNull()
  })

  it('with an entry open, the header and the list step aside below lg and the entry names its way back', () => {
    draw(PATH_A)
    phoneHidesIt(header())
    phoneHidesIt(list())
    const control = back()
    expect(control).not.toBeNull()
    // The back row is the phone's: from `lg` the list stands beside the entry and needs no way back.
    expect(control!.closest('.lg\\:hidden')).not.toBeNull()
    expect(control!).toHaveTextContent('Entries')
  })

  it('both panes stay mounted while an entry is open, so the desktop keeps its two columns', () => {
    draw(PATH_A)
    // The same card the list showed before the entry opened — hidden on a phone, beside it from lg.
    expect(list()).toContainElement(screen.getAllByText('Entry A')[0])
    expect(screen.getByTestId('knowledge-detail')).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 1, name: 'Knowledge' })).toBeInTheDocument()
  })

  it('the way back leads to the list address, not wherever the browser came from', async () => {
    draw(PATH_A)
    fireEvent.click(back()!)
    await waitFor(() => expect(screen.getByTestId('address')).toHaveTextContent(new RegExp(`^${BASE}$`)))
    expect(back()).toBeNull()
    expect(header().className).not.toMatch(/(^|\s)hidden(\s|$)/)
  })
})

/**
 * The page's header on a phone (KR-48): a short pinned part and a block of filters behind a button.
 *
 * jsdom applies no media queries, so this pins the classes and the DOM the phone layout rests on —
 * the button is `lg:hidden`, the block keeps its node in both states — and, with `matchMedia`
 * stubbed, WHERE the six relocated controls stand on each side of `lg`. That the list then fills a
 * 375×667 screen is the Playwright leg's claim (`Knowledge — the phone keeps the list on screen
 * under its filters`), not this file's.
 */
describe('KnowledgePage on a phone — the filters fold behind one button', () => {
  beforeEach(() => {
    world.entries = [item(A, 'Entry A')]
    mounts.mostRead = 0
    mounts.requirements = 0
  })
  afterEach(() => vi.unstubAllGlobals())

  /** Answer `matchMedia` as a screen narrower than `lg` would. */
  function onAPhone() {
    vi.stubGlobal('matchMedia', vi.fn(() => ({
      matches: false,
      addEventListener: () => {},
      removeEventListener: () => {},
    })))
  }
  const filters = () => screen.getByRole('button', { name: /^Filters/ })
  const block = () => document.getElementById(filters().getAttribute('aria-controls') ?? '') as HTMLElement
  const folded = (el: HTMLElement) => /(^|\s)hidden(\s|$)/.test(el.className)

  it('draws the button below lg only, folded, naming the block it opens', () => {
    draw(BASE)
    expect(filters().className).toMatch(/(^|\s)lg:hidden(\s|$)/)
    expect(filters()).toHaveAttribute('aria-expanded', 'false')
    expect(block()).not.toBeNull()
    expect(folded(block())).toBe(true)
    // From lg the block is no box of its own: its panels stand in the header as they always have.
    expect(block().className).toMatch(/(^|\s)lg:contents(\s|$)/)
  })

  it('keeps the block in the DOM in both states and changes only its class', () => {
    draw(BASE)
    const node = block()
    fireEvent.click(filters())
    expect(filters()).toHaveAttribute('aria-expanded', 'true')
    expect(block()).toBe(node)
    expect(folded(node)).toBe(false)
    fireEvent.click(filters())
    expect(block()).toBe(node)
    expect(folded(node)).toBe(true)
  })

  it('folds Most-read and Requirements without unmounting them, and they keep one window', () => {
    draw(BASE)
    expect(block()).toContainElement(screen.getByTestId('most-read-panel'))
    expect(block()).toContainElement(screen.getByTestId('requirements-panel'))
    for (let i = 0; i < 4; i += 1) fireEvent.click(filters())
    expect(mounts).toEqual({ mostRead: 1, requirements: 1 })
    // Inside the block on a phone there is no second scroll window; from lg Requirements keeps its own.
    const holder = screen.getByTestId('requirements-panel').parentElement as HTMLElement
    expect(holder.className).not.toMatch(/(^|\s)(overflow-y-auto|max-h-\[40vh\])(\s|$)/)
    expect(holder.className).toMatch(/(^|\s)lg:overflow-y-auto(\s|$)/)
    expect(holder.className).toMatch(/(^|\s)lg:max-h-\[40vh\](\s|$)/)
  })

  it('counts the narrowings a folded block hides — none printed at zero, a type and deleted make 2', () => {
    draw(BASE)
    expect(filters()).toHaveTextContent(/^Filters$/)
    fireEvent.click(screen.getByText('1 note'))
    expect(filters()).toHaveTextContent(/^Filters\s*1\b/)
    fireEvent.click(screen.getByRole('button', { name: 'Show deleted' }))
    expect(filters()).toHaveTextContent(/^Filters\s*2\b/)
  })

  it('counts "Branch not measured" when on, and the listing asks for those entries (HK-D25 rule 8)', () => {
    draw(BASE)
    expect(world.asked?.onlyLineUnmeasured).toBeFalsy()
    fireEvent.click(screen.getByRole('button', { name: 'Branch not measured' }))
    expect(filters()).toHaveTextContent(/^Filters\s*1\b/)
    expect(world.asked?.onlyLineUnmeasured).toBe(true)
  })

  it('on a phone the branch, Select, Check diagrams, sort, types and toggles stand in the block', () => {
    onAPhone()
    draw(BASE)
    const inside = within(block())
    expect(inside.getByRole('button', { name: 'Select' })).toBeInTheDocument()
    expect(inside.getByRole('button', { name: 'Check diagrams' })).toBeInTheDocument()
    expect(inside.getByRole('button', { name: 'Show deleted' })).toBeInTheDocument()
    expect(inside.getByText('1 note')).toBeInTheDocument()
    expect(inside.getByRole('button', { name: /Last updated/ })).toBeInTheDocument()
    // What stays pinned: the count and the search box.
    expect(block()).not.toContainElement(screen.getByText('1 entries'))
    expect(block()).not.toContainElement(screen.getByPlaceholderText(/search titles or tags/i))
  })

  it('from lg the same controls stand in the header rows, outside the block (control)', () => {
    draw(BASE)
    expect(block()).not.toContainElement(screen.getByRole('button', { name: 'Select' }))
    expect(block()).not.toContainElement(screen.getByText('1 note'))
    expect(header()).toContainElement(screen.getByRole('button', { name: 'Select' }))
  })

  it('opening an entry and coming back keeps the block as it was', async () => {
    draw(BASE)
    fireEvent.click(filters())
    fireEvent.click(screen.getByText('Entry A'))
    await waitFor(() => expect(screen.getByTestId('address')).toHaveTextContent(PATH_A))
    fireEvent.click(back()!)
    await waitFor(() => expect(screen.getByTestId('address')).toHaveTextContent(new RegExp(`^${BASE}$`)))
    expect(filters()).toHaveAttribute('aria-expanded', 'true')
    expect(mounts).toEqual({ mostRead: 1, requirements: 1 })
  })
})
