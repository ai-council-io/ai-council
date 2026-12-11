import { describe, expect, it, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router'
import { DefectsPage } from './DefectsPage'

/**
 * The Defects page reads the register from the same listing `list_defects` reads, says on every
 * visit whether its open count is whole, and moves a status by writing the entry the way
 * `update_defect` does — tags swapped in place, a dated section appended, under the hash it read,
 * from the line the page reads.
 */

const http = { get: vi.fn(), put: vi.fn() }
vi.mock('@/lib/api-client', () => ({
  apiClient: {
    get: (...a: unknown[]) => http.get(...a),
    put: (...a: unknown[]) => http.put(...a),
  },
}))
vi.mock('@/features/branches/components/BranchPicker', () => ({ BranchPicker: () => null }))
vi.mock('sonner', () => ({ toast: { success: vi.fn() } }))

const P = 'p1'
function entry(id: string, status: string, severity: string, component = 'ui', title = `Defect ${id}`) {
  const tags = ['defect', 'measured']
  if (status) tags.push(`defect-status-${status}`)
  tags.push(`defect-severity-${severity}`, `defect-component-${component}`)
  return { fqn: `${P}::knowledge/note/${id}`, title, tags, created_at: '2026-12-01T00:00:00Z', updated_at: null as string | null }
}

let listing: ReturnType<typeof entry>[] = []
let vocabulary: () => Promise<unknown>
let fixCommits: () => Promise<unknown>
const searchedNothingFound = {
  commits: [],
  repositories: [{ repo_id: 'r1', repo_name: 'ai-council', searched: 'the default branch main', shallow: false, reason: '' }],
  cut: false,
  problem: '',
  unreadable_reason: '',
}
const detail = {
  fqn: `${P}::knowledge/note/aaaaaaaa1`,
  title: 'Defect aaaaaaaa1',
  tags: ['defect', 'measured', 'defect-status-open', 'defect-severity-major', 'defect-component-ui'],
  content: '## Symptom\n\nIt breaks.\n',
  content_hash: 'h-read',
}

beforeEach(() => {
  http.get.mockReset()
  http.put.mockReset()
  vocabulary = async () => ({ analysed: true, groups: [], path_segments: [], components: ['ui'] })
  fixCommits = async () => searchedNothingFound
  http.get.mockImplementation(async (url: string) => {
    if (url.endsWith('/defects')) return { data: { counts: { total: listing.length }, rows: listing } }
    if (url.endsWith('/components')) return { data: await vocabulary() }
    if (url.endsWith('/defects/fix-commits')) return { data: await fixCommits() }
    return { data: detail }
  })
  http.put.mockResolvedValue({ data: { fqn: detail.fqn } })
})

function Where() {
  const location = useLocation()
  return <output data-testid="where">{location.pathname + location.search}</output>
}

function renderAt(path: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route
            path="/projects/:id/defects/:defectId?"
            element={
              <>
                <DefectsPage />
                <Where />
              </>
            }
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

function where() {
  return screen.getByTestId('where').textContent
}

describe('DefectsPage', () => {
  it("reads the register's rows from graph-service's narrow read, on the chosen branch", async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major')]
    renderAt(`/projects/${P}/defects?branch=feat-x`)
    await screen.findByTestId('defects-open-count')
    const [url, opts] = http.get.mock.calls[0]
    expect(url).toBe(`/projects/${P}/defects`)
    expect(opts.params).toEqual({ rows: 'true', branch: 'feat-x' })
  })

  it('says the count is whole when every defect has one status', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major'), entry('bbbbbbbb2', 'fixed', 'minor')]
    renderAt(`/projects/${P}/defects`)
    expect(await screen.findByTestId('defects-open-count')).toHaveTextContent('1')
    expect(screen.getByTestId('defects-without-status')).toHaveTextContent('this count is whole')
  })

  it('names the defects in no status count, and lists them', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major'), entry('cccccccc3', '', 'major')]
    renderAt(`/projects/${P}/defects`)
    expect(await screen.findByTestId('defects-without-status')).toHaveTextContent('1 entry tagged defect has no status')
    fireEvent.click(screen.getByRole('tab', { name: /Without a status/ }))
    const column = screen.getByRole('region', { name: 'Without a status' })
    expect(within(column).getByText('Defect cccccccc3')).toBeInTheDocument()
  })

  it('narrows the board to one severity and keeps a zero facet on screen', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major'), entry('dddddddd4', 'open', 'blocker')]
    renderAt(`/projects/${P}/defects`)
    await screen.findByTestId('defects-open-count')
    fireEvent.click(screen.getByRole('button', { name: /blocker/i }))
    const open = screen.getByRole('region', { name: 'Open' })
    expect(within(open).queryByText('Defect aaaaaaaa1')).toBeNull()
    expect(within(open).getByText('Defect dddddddd4')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /minor/i })).toHaveTextContent('0')
  })
})

describe('the list for triage', () => {
  function titles() {
    return screen.getAllByTestId('defect-card').map((c) => within(c).getByRole('link').textContent)
  }

  it('opens on the open defects, the blocker first and the oldest first within a severity', async () => {
    listing = [
      { ...entry('aaaaaaaa1', 'open', 'minor'), created_at: '2026-12-03T00:00:00Z' },
      { ...entry('bbbbbbbb2', 'open', 'major'), created_at: '2026-12-01T00:00:00Z' },
      { ...entry('cccccccc3', 'open', 'blocker'), created_at: '2026-12-04T00:00:00Z' },
      { ...entry('dddddddd4', 'open', 'major'), created_at: '2026-12-02T00:00:00Z' },
      entry('eeeeeeee5', 'fixed', 'blocker'),
    ]
    renderAt(`/projects/${P}/defects`)
    await screen.findByTestId('defects-open-count')
    expect(screen.getByRole('tab', { name: /Open/ })).toHaveAttribute('aria-selected', 'true')
    expect(titles()).toEqual(['Defect cccccccc3', 'Defect bbbbbbbb2', 'Defect dddddddd4', 'Defect aaaaaaaa1'])
  })

  it('names every status tab with its count and shows the closed ones under their own', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major'), entry('bbbbbbbb2', 'fixed', 'minor'), entry('cccccccc3', 'wontfix', 'minor')]
    renderAt(`/projects/${P}/defects`)
    await screen.findByTestId('defects-open-count')
    expect(screen.getByRole('tab', { name: /In progress/ })).toHaveTextContent('0')
    fireEvent.click(screen.getByRole('tab', { name: /Closed/ }))
    expect(screen.getByRole('tab', { name: /Closed/ })).toHaveTextContent('2')
    const closed = screen.getByRole('region', { name: 'Closed' })
    expect(within(closed).getByText('Defect bbbbbbbb2')).toBeInTheDocument()
    expect(within(closed).getByText("won't fix")).toBeInTheDocument()
    expect(within(closed).queryByText('Defect aaaaaaaa1')).toBeNull()
  })

  it('shows a title without the "Defect:" its row already says, the full title on hover', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major', 'ui', 'Дефект: список пуст — ui')]
    renderAt(`/projects/${P}/defects`)
    const link = await screen.findByRole('link', { name: 'список пуст' })
    expect(link).toHaveAttribute('title', 'Дефект: список пуст — ui')
  })

  it('narrows to the defects that need triage', async () => {
    const triaged = entry('aaaaaaaa1', 'open', 'major')
    triaged.tags.push('defect-triage-needed')
    listing = [triaged, entry('bbbbbbbb2', 'open', 'major')]
    renderAt(`/projects/${P}/defects`)
    await screen.findByTestId('defects-open-count')
    const toggle = screen.getByRole('button', { name: /Needs triage/ })
    expect(toggle).toHaveTextContent('1')
    fireEvent.click(toggle)
    expect(titles()).toEqual(['Defect aaaaaaaa1'])
    expect(within(screen.getAllByTestId('defect-card')[0]).getByText('needs triage')).toBeInTheDocument()
  })

  it('gives a row no button of its own: the title opens the panel, and the status is changed there', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major')]
    renderAt(`/projects/${P}/defects`)
    const row = (await screen.findAllByTestId('defect-card'))[0]
    expect(within(row).queryByRole('button')).toBeNull()
    fireEvent.click(within(row).getByRole('link', { name: 'Defect aaaaaaaa1' }))
    const panel = await screen.findByRole('region', { name: 'Defect aaaaaaaa' })
    expect(within(panel).getByTestId('defect-status-form')).toBeInTheDocument()
  })
})

describe('components outside the project\'s vocabulary', () => {
  it('reads the vocabulary graph-service answers for the project', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major')]
    renderAt(`/projects/${P}/defects`)
    await screen.findByTestId('defects-vocabulary')
    expect(http.get.mock.calls.map(([url]) => url)).toContain(`/projects/${P}/components`)
  })

  it('marks a foreign component in the strip of where defects accumulate, and narrows the list to it', async () => {
    vocabulary = async () => ({ analysed: true, groups: ['graph-service'], path_segments: ['ui'], components: ['graph-service', 'ui'] })
    listing = [entry('aaaaaaaa1', 'open', 'major', 'ui'), entry('ffffffff6', 'open', 'major', 'orchestrator')]
    renderAt(`/projects/${P}/defects`)
    const line = await screen.findByTestId('defects-vocabulary')
    await waitFor(() => expect(line).toHaveTextContent('1 component is neither an architecture group nor a top directory'))
    expect(line).not.toHaveTextContent(/\bui\b/)
    const strip = screen.getByRole('group', { name: 'Where open defects are' })
    const foreign = within(strip).getByRole('button', { name: /orchestrator/ })
    expect(foreign).toHaveAccessibleDescription(/not a component of this project/)
    expect(within(strip).getByRole('button', { name: /^ui/ })).not.toHaveAccessibleDescription(/not a component/)
    fireEvent.click(foreign)
    expect(foreign).toHaveAttribute('aria-pressed', 'true')
    expect(where()).toBe(`/projects/${P}/defects?component=orchestrator`)
    const open = screen.getByRole('region', { name: 'Open' })
    expect(within(open).queryByText('Defect aaaaaaaa1')).toBeNull()
    expect(within(open).getByText('Defect ffffffff6')).toBeInTheDocument()
  })

  it('says every component is known when none is foreign', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major', 'ui')]
    renderAt(`/projects/${P}/defects`)
    const line = await screen.findByTestId('defects-vocabulary')
    await waitFor(() => expect(line).toHaveTextContent('Every component a defect names'))
  })

  it('says the project has no vocabulary yet rather than calling every component foreign', async () => {
    vocabulary = async () => ({ analysed: false, groups: [], path_segments: [], components: [] })
    listing = [entry('aaaaaaaa1', 'open', 'major', 'orchestrator')]
    renderAt(`/projects/${P}/defects`)
    const line = await screen.findByTestId('defects-vocabulary')
    await waitFor(() => expect(line).toHaveTextContent('has not been analysed'))
    expect(within(line).queryByRole('button')).toBeNull()
  })

  it('says the vocabulary could not be read, with the cause, and still shows the register', async () => {
    vocabulary = async () => {
      throw new Error('graph-service is down')
    }
    listing = [entry('aaaaaaaa1', 'open', 'major', 'orchestrator')]
    renderAt(`/projects/${P}/defects`)
    const line = await screen.findByTestId('defects-vocabulary')
    await waitFor(() => expect(line).toHaveTextContent('could not be read'))
    expect(line).toHaveTextContent('not that none is')
    expect(screen.getByTestId('defects-open-count')).toHaveTextContent('1')
  })
})

describe('where open defects accumulate', () => {
  it('lists the components by their open defects, most first, and the select is gone', async () => {
    listing = [
      entry('aaaaaaaa1', 'open', 'major', 'ui'),
      entry('bbbbbbbb2', 'open', 'minor', 'graph-service'),
      entry('cccccccc3', 'in-progress', 'major', 'graph-service'),
      entry('dddddddd4', 'fixed', 'major', 'scripts'),
    ]
    renderAt(`/projects/${P}/defects`)
    await screen.findByTestId('defects-open-count')
    const strip = screen.getByRole('group', { name: 'Where open defects are' })
    const names = within(strip).getAllByRole('button').map((b) => b.textContent)
    expect(names.slice(0, 3)).toEqual(['graph-service2', 'ui1', 'scripts0'])
    expect(screen.queryByTestId('defects-component-filter')).toBeNull()
  })

  it('keeps the chosen component on screen at 0 when another filter leaves none of it', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major', 'ui'), entry('bbbbbbbb2', 'open', 'blocker', 'graph-service')]
    renderAt(`/projects/${P}/defects?component=ui&severity=blocker`)
    await screen.findByTestId('defects-open-count')
    const strip = screen.getByRole('group', { name: 'Where open defects are' })
    const chosen = within(strip).getByRole('button', { name: /^ui/ })
    expect(chosen).toHaveAttribute('aria-pressed', 'true')
    expect(chosen).toHaveTextContent('0')
    fireEvent.click(chosen)
    expect(where()).toBe(`/projects/${P}/defects?severity=blocker`)
  })
})

describe('on a phone', () => {
  function asPhone() {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: false, media: query, addEventListener: () => {}, removeEventListener: () => {},
    }))
  }

  it('folds the facets behind Filters, which counts those set and opens them', async () => {
    asPhone()
    try {
      listing = [entry('aaaaaaaa1', 'open', 'major'), entry('bbbbbbbb2', 'open', 'minor', 'scripts')]
      renderAt(`/projects/${P}/defects?severity=major&triage=1`)
      await screen.findByTestId('defects-open-count')
      const toggle = screen.getByRole('button', { name: /Filters/ })
      expect(toggle).toHaveAttribute('aria-expanded', 'false')
      expect(toggle).toHaveTextContent('2 active')
      const block = document.getElementById(toggle.getAttribute('aria-controls')!)!
      expect(block).toHaveClass('hidden')
      expect(within(block).getByRole('combobox', { name: 'Order' })).toBeInTheDocument()
      expect(within(block).getByRole('group', { name: 'Where open defects are' })).toBeInTheDocument()
      fireEvent.click(toggle)
      expect(toggle).toHaveAttribute('aria-expanded', 'true')
      expect(block).not.toHaveClass('hidden')
      expect(screen.getAllByRole('combobox', { name: 'Order' })).toHaveLength(1)
    } finally {
      vi.unstubAllGlobals()
    }
  })
})

describe('searching the titles', () => {
  it('narrows every tab to the titles that hold the words, ignoring case, and keeps the search in the address', async () => {
    listing = [
      entry('aaaaaaaa1', 'open', 'major', 'ui', 'Defect: Login fails on Safari — ui'),
      entry('bbbbbbbb2', 'open', 'major', 'ui', 'Defect: export hangs — ui'),
      entry('cccccccc3', 'fixed', 'major', 'ui', 'Defect: login page blank — ui'),
    ]
    renderAt(`/projects/${P}/defects`)
    await screen.findByTestId('defects-open-count')
    fireEvent.change(screen.getByRole('textbox', { name: 'Search defect titles' }), { target: { value: 'LOGIN' } })
    await waitFor(() => expect(where()).toBe(`/projects/${P}/defects?q=LOGIN`))
    const open = screen.getByRole('region', { name: 'Open' })
    expect(within(open).getByText('Login fails on Safari')).toBeInTheDocument()
    expect(within(open).queryByText('export hangs')).toBeNull()
    expect(screen.getByRole('tab', { name: /Closed/ })).toHaveTextContent('1')
  })

  it('says nothing matches and offers to clear, rather than an empty list', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major')]
    renderAt(`/projects/${P}/defects?q=zzz`)
    await screen.findByTestId('defects-open-count')
    fireEvent.click(screen.getByRole('button', { name: /Clear filters/ }))
    expect(where()).toBe(`/projects/${P}/defects`)
    expect(screen.getByText('Defect aaaaaaaa1')).toBeInTheDocument()
  })
})

describe('the closed defects', () => {
  it('come most recently closed first and say when they were closed, not how old they are', async () => {
    listing = [
      { ...entry('aaaaaaaa1', 'fixed', 'major'), created_at: '2026-11-01T00:00:00Z', updated_at: '2026-11-02T00:00:00Z' },
      { ...entry('bbbbbbbb2', 'wontfix', 'major'), created_at: '2026-10-01T00:00:00Z', updated_at: '2026-12-05T00:00:00Z' },
      { ...entry('cccccccc3', 'fixed', 'major'), created_at: '2026-12-04T00:00:00Z', updated_at: '2026-12-04T00:00:00Z' },
    ]
    renderAt(`/projects/${P}/defects?tab=closed`)
    await screen.findByTestId('defects-open-count')
    const cards = screen.getAllByTestId('defect-card')
    expect(cards.map((c) => within(c).getByRole('link').textContent)).toEqual([
      'Defect bbbbbbbb2', 'Defect cccccccc3', 'Defect aaaaaaaa1',
    ])
    expect(cards[0]).toHaveTextContent(/closed \d+ d ago/)
    expect(screen.getByRole('combobox', { name: 'Order' })).toHaveValue('closed')
  })
})

describe('commits that say they fix an open defect', () => {
  function fixCall() {
    return http.get.mock.calls.find(([url]) => String(url).endsWith('/defects/fix-commits'))
  }

  it('asks about the open and in-progress defects only, on the page\'s branch', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major'), entry('bbbbbbbb2', 'in-progress', 'minor'), entry('cccccccc3', 'fixed', 'minor')]
    renderAt(`/projects/${P}/defects?branch=feat-x`)
    await screen.findByTestId('defects-fix-commits')
    const [url, opts] = fixCall() ?? []
    expect(url).toBe(`/projects/${P}/defects/fix-commits`)
    expect(opts.params).toEqual({ ids: 'aaaaaaaa,bbbbbbbb', branch: 'feat-x' })
  })

  it('asks nothing and says nothing when no defect is open', async () => {
    listing = [entry('cccccccc3', 'fixed', 'minor')]
    renderAt(`/projects/${P}/defects`)
    await screen.findByTestId('defects-open-count')
    expect(fixCall()).toBeUndefined()
    expect(screen.queryByTestId('defects-fix-commits')).toBeNull()
  })

  it('says which repository was searched when no commit says it fixes an open defect', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major')]
    renderAt(`/projects/${P}/defects`)
    const line = await screen.findByTestId('defects-fix-commits')
    expect(line).toHaveTextContent('No commit on this branch says it fixes an open defect')
    expect(line).toHaveTextContent('ai-council')
    expect(screen.queryByTestId('defect-fix-commit')).toBeNull()
  })

  it('marks the defect a commit names, and proposes closing it with evidence rather than closing it', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major'), entry('bbbbbbbb2', 'open', 'minor')]
    fixCommits = async () => ({
      ...searchedNothingFound,
      commits: [{ repo_id: 'r1', sha: '0123456789abcdef', subject: 'Fixes aaaaaaaa: the parser', defect_ids: ['aaaaaaaa'] }],
    })
    renderAt(`/projects/${P}/defects`)
    const line = await screen.findByTestId('defects-fix-commits')
    expect(line).toHaveTextContent('1 commit on this branch says it fixes an open defect')
    expect(line).toHaveTextContent('its author’s claim')
    const marks = await screen.findAllByTestId('defect-fix-commit')
    expect(marks).toHaveLength(1)
    expect(marks[0]).toHaveTextContent('0123456')
    expect(marks[0]).toHaveAttribute('title', expect.stringContaining('Fixes aaaaaaaa: the parser'))
    const cards = screen.getAllByTestId('defect-card')
    const marked = cards.find((c) => within(c).queryByTestId('defect-fix-commit'))
    expect(marked).toHaveTextContent('aaaaaaaa')
    expect(http.put).not.toHaveBeenCalled()
  })

  it('names a shallow clone and a repository it could not search', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major')]
    fixCommits = async () => ({
      ...searchedNothingFound,
      repositories: [
        { repo_id: 'r1', repo_name: 'ai-council', searched: 'branch main', shallow: true, reason: '' },
        { repo_id: 'r2', repo_name: 'docs', searched: '', shallow: false, reason: 'git could not list the branches' },
      ],
    })
    renderAt(`/projects/${P}/defects`)
    const line = await screen.findByTestId('defects-fix-commits')
    expect(line).toHaveTextContent('truncated history')
    expect(line).toHaveTextContent('docs was not searched: git could not list the branches')
  })

  it('says the search did not run, with the cause, and keeps the register', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major')]
    fixCommits = async () => {
      // The apiClient interceptor has already put the server's sentence in the message (AF-141).
      throw new Error('orchestrator is unavailable')
    }
    renderAt(`/projects/${P}/defects`)
    const line = await screen.findByTestId('defects-fix-commits')
    expect(line).toHaveTextContent('could not be searched')
    expect(line).toHaveTextContent('orchestrator is unavailable')
    expect(screen.getByTestId('defects-open-count')).toHaveTextContent('1')
  })
})

describe('the panel of one defect', () => {
  it('opens beside the list from its title, and the address names it with the view kept', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major'), entry('bbbbbbbb2', 'open', 'minor')]
    renderAt(`/projects/${P}/defects?branch=feat-x`)
    fireEvent.click(await screen.findByRole('link', { name: 'Defect aaaaaaaa1' }))
    expect(where()).toBe(`/projects/${P}/defects/aaaaaaaa?branch=feat-x`)
    const panel = await screen.findByRole('region', { name: 'Defect aaaaaaaa' })
    expect(await within(panel).findByText('It breaks.')).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Open' })).toBeInTheDocument()
    expect(within(screen.getAllByTestId('defect-card')[0]).getByRole('link')).toHaveAttribute('aria-current', 'true')
  })

  it('opens on a cold load even when the defect is not in the tab the list shows', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major'), entry('eeeeeeee5', 'fixed', 'minor')]
    renderAt(`/projects/${P}/defects/eeeeeeee`)
    const panel = await screen.findByRole('region', { name: 'Defect eeeeeeee' })
    expect(within(panel).getByRole('heading', { level: 2 })).toHaveTextContent('Defect eeeeeeee5')
    expect(within(screen.getByRole('region', { name: 'Open' })).queryByText('Defect eeeeeeee5')).toBeNull()
  })

  it('says the line holds no defect by that id, and offers the way back', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major')]
    renderAt(`/projects/${P}/defects/cccccccc?branch=feat-x`)
    const panel = await screen.findByRole('region', { name: 'Defect cccccccc' })
    expect(panel).toHaveTextContent('No defect cccccccc is recorded on this line')
    fireEvent.click(within(panel).getByRole('button', { name: 'Back to defects' }))
    expect(where()).toBe(`/projects/${P}/defects?branch=feat-x`)
  })

  it('returns to the list, the view kept, from the back control and from Close', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major')]
    renderAt(`/projects/${P}/defects/aaaaaaaa?tab=open&sort=oldest`)
    const panel = await screen.findByRole('region', { name: 'Defect aaaaaaaa' })
    fireEvent.click(within(panel).getByRole('button', { name: 'Back to defects' }))
    expect(where()).toBe(`/projects/${P}/defects?tab=open&sort=oldest`)
    expect(screen.queryByRole('region', { name: 'Defect aaaaaaaa' })).toBeNull()
    fireEvent.click(screen.getByRole('link', { name: 'Defect aaaaaaaa1' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Close the defect' }))
    expect(where()).toBe(`/projects/${P}/defects?tab=open&sort=oldest`)
  })

  it('shows the history of the status apart from the text, and links the entry in Knowledge', async () => {
    listing = [entry('aaaaaaaa1', 'in-progress', 'major')]
    http.get.mockImplementation(async (url: string) => {
      if (url.endsWith('/defects')) return { data: { counts: { total: listing.length }, rows: listing } }
      if (url.endsWith('/components')) return { data: await vocabulary() }
      if (url.endsWith('/defects/fix-commits')) return { data: await fixCommits() }
      return { data: { ...detail, content: '## Symptom\n\nIt breaks.\n\n## Status 2026-12-05: open → in-progress\n\nTaking it.\n' } }
    })
    renderAt(`/projects/${P}/defects/aaaaaaaa`)
    const panel = await screen.findByRole('region', { name: 'Defect aaaaaaaa' })
    const history = await within(panel).findByRole('list', { name: 'History of the status' })
    expect(history).toHaveTextContent('2026-12-05')
    expect(history).toHaveTextContent('open → in progress')
    expect(history).toHaveTextContent('Taking it.')
    expect(within(panel).getByRole('link', { name: /Open in Knowledge/ })).toHaveAttribute(
      'href',
      `/projects/${P}/knowledge/note/aaaaaaaa1`,
    )
  })
})

describe('the panel header', () => {
  it('names a defect that needs triage, as its row does', async () => {
    const triaged = entry('aaaaaaaa1', 'open', 'major')
    triaged.tags.push('defect-triage-needed')
    listing = [triaged]
    renderAt(`/projects/${P}/defects/aaaaaaaa`)
    const panel = await screen.findByRole('region', { name: 'Defect aaaaaaaa' })
    expect(within(panel).getByTestId('defect-panel-meta')).toHaveTextContent('needs triage')
  })
})

describe('changing a status from the panel', () => {
  async function openPanelFor(id: string, tab = '') {
    renderAt(`/projects/${P}/defects/${id}?branch=feat-x${tab ? `&tab=${tab}` : ''}`)
    return screen.findByRole('region', { name: `Defect ${id}` })
  }

  it('writes the tags in place, the dated section and the read hash, from the page\'s branch', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major')]
    const panel = await openPanelFor('aaaaaaaa')
    fireEvent.click(within(panel).getByRole('radio', { name: 'Fixed' }))
    fireEvent.change(within(panel).getByLabelText(/what proves it/i), { target: { value: 'test_x red then green' } })
    fireEvent.click(within(panel).getByRole('button', { name: 'Mark fixed' }))
    await waitFor(() => expect(http.put).toHaveBeenCalledTimes(1))
    const [url, body, opts] = http.put.mock.calls[0]
    expect(url).toBe(`/projects/${P}/knowledge/${encodeURIComponent(detail.fqn)}`)
    expect(body.tags).toEqual(['defect', 'measured', 'defect-status-fixed', 'defect-severity-major', 'defect-component-ui'])
    expect(body.content).toMatch(/^## Symptom\n\nIt breaks\.\n\n## Status \d{4}-\d\d-\d\d: open → fixed\n\nEvidence: test_x red then green\n$/)
    expect(body.expected_content_hash).toBe('h-read')
    expect(opts.params).toEqual({ branch: 'feat-x' })
  })

  it('does not send "fixed" without evidence', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major')]
    const panel = await openPanelFor('aaaaaaaa')
    fireEvent.click(within(panel).getByRole('radio', { name: 'Fixed' }))
    expect(within(panel).getByRole('button', { name: 'Mark fixed' })).toBeDisabled()
  })

  it('offers a closed defect only the way back to open', async () => {
    listing = [entry('eeeeeeee5', 'fixed', 'major')]
    const panel = await openPanelFor('eeeeeeee', 'closed')
    expect(within(panel).getAllByRole('radio').map((r) => r.textContent)).toEqual(['Open'])
  })

  it('shows the server\'s refusal and keeps what was typed', async () => {
    listing = [entry('aaaaaaaa1', 'open', 'major')]
    http.put.mockRejectedValue(new Error('The entry changed since you read it; read it again.'))
    const panel = await openPanelFor('aaaaaaaa')
    fireEvent.change(within(panel).getByLabelText(/Note/), { target: { value: 'taking it' } })
    fireEvent.click(within(panel).getByRole('button', { name: 'Mark in progress' }))
    expect(await within(panel).findByTestId('defect-move-error')).toHaveTextContent('The entry changed since you read it')
    expect(within(panel).getByLabelText(/Note/)).toHaveValue('taking it')
  })
})
