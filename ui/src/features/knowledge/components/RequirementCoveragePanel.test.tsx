/**
 * The Requirements panel (KC-2.13, R-KR-45) shows the breaks graph-service decided, empty ones
 * included, and keeps the fold: collapsed it is one row carrying the count and whether anything broke.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router'
import { RequirementCoveragePanel } from './RequirementCoveragePanel'
import { apiClient } from '@/lib/api-client'
import type { RequirementCoverageReport } from '../api/use-requirement-coverage'

const PID = 'p-1'

/** The report, every list at rest — a test that is about a break names it. */
function report(over: Partial<RequirementCoverageReport> = {}): RequirementCoverageReport {
  return {
    requirements: [
      {
        id: 'R-KR-01', fqn: `${PID}::knowledge/decision/r1`, title: 'R-KR-01 · an edit raises a review',
        status: 'implemented', tests: [{ path: 'tests/test_a.py', test: 'test_a', line: 3 }],
        items: [{ fqn: `${PID}::knowledge/note/i1`, title: 'KC-2.3 · sweep', status: 'done' }],
      },
      {
        id: 'R-KR-02', fqn: `${PID}::knowledge/decision/r2`, title: 'R-KR-02 · not built yet',
        status: 'not-implemented', tests: [],
        items: [{ fqn: `${PID}::knowledge/note/i2`, title: 'KC-2.20 · narrow', status: 'open' }],
      },
    ],
    unknown_references: [],
    duplicates: [],
    untested: [],
    unnamed: [],
    no_open_item: [],
    items_without_status: [],
    tested_but_not_implemented: [],
    unreadable_files: [],
    untested_unknown: '',
    reason: '',
    items_read: 1,
    ...over,
  }
}

function renderPanel(data: RequirementCoverageReport) {
  vi.spyOn(apiClient, 'get').mockResolvedValue({ data } as never)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <RequirementCoveragePanel projectId={PID} />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

async function expand() {
  fireEvent.click(await screen.findByRole('button', { name: /requirements/i }))
}

// requirement: R-KR-45
describe('RequirementCoveragePanel', () => {
  beforeEach(() => vi.restoreAllMocks())

  it('starts collapsed, with the count and a traced verdict when nothing broke', async () => {
    renderPanel(report())

    const header = await screen.findByRole('button', { name: /requirements/i })
    expect(header).toHaveAttribute('aria-expanded', 'false')
    expect(header).toHaveTextContent(/2 requirements,\s*traced/)
    expect(screen.queryByText('R-KR-01 · an edit raises a review')).not.toBeInTheDocument()
  })

  it('names how many breaks there are while collapsed', async () => {
    renderPanel(report({ untested: ['R-KR-01'], unnamed: ['R-KR-01', 'R-KR-02'] }))

    expect(await screen.findByRole('button', { name: /requirements/i })).toHaveTextContent(/3 breaks/i)
  })

  it('shows every break kind, an empty one saying none', async () => {
    renderPanel(report({
      untested: ['R-KR-01'],
      unknown_references: [{ id: 'R-KR-99', path: 'tests/test_x.py', test: 'test_ghost', line: 9 }],
    }))
    await expand()

    const untested = screen.getByTestId('break-untested')
    expect(within(untested).getByText('R-KR-01')).toBeInTheDocument()
    const unknown = screen.getByTestId('break-unknown_references')
    expect(unknown).toHaveTextContent('R-KR-99')
    expect(unknown).toHaveTextContent('tests/test_x.py')
    expect(screen.getByTestId('break-duplicates')).toHaveTextContent(/none/i)
    expect(screen.getByTestId('break-unnamed')).toHaveTextContent(/none/i)
  })

  // The interface is English. The notation reads an item line by «Requirements:» as well as by
  // «Требования:» (ai_council_shared.requirements), so the panel's own words name the English one —
  // every break filled, so every sentence the panel can say is on screen.
  it('writes its own words in English, naming the item line as «Requirements:»', async () => {
    renderPanel(report({
      duplicates: [{ id: 'R-KR-01', entries: [
        { fqn: `${PID}::knowledge/decision/r1`, title: 'R-KR-01 · an edit raises a review', status: '' },
        { fqn: `${PID}::knowledge/decision/r1b`, title: 'R-KR-01 · twice', status: '' },
      ] }],
      unknown_references: [{ id: 'R-KR-99', path: 'tests/test_x.py', test: 'test_ghost', line: 9 }],
      untested: ['R-KR-01'],
      unnamed: ['R-KR-02'],
      no_open_item: ['R-KR-02'],
      items_without_status: [{ fqn: `${PID}::knowledge/note/i9`, title: 'KC-9 · no tag', status: 'unstated' }],
      tested_but_not_implemented: ['R-KR-02'],
    }))
    await expand()

    expect(screen.getByTestId('break-unnamed')).toHaveTextContent('«Requirements:» line')
    expect(document.body.textContent).not.toMatch(/\p{Script=Cyrillic}/u)
  })

  // requirement: R-KR-45
  it('names a requirement nobody will close, and counts the open items beside every row', async () => {
    renderPanel(report({ no_open_item: ['R-KR-01'] }))
    await expand()

    expect(within(screen.getByTestId('break-no_open_item')).getByText('R-KR-01')).toBeInTheDocument()
    const owed = screen.getByTestId('requirement-R-KR-01')
    expect(owed).toHaveTextContent(/1 item, 0 open/)
    expect(owed.querySelector('[data-break]')).not.toBeNull()
    expect(screen.getByTestId('requirement-R-KR-02')).toHaveTextContent(/1 item, 1 open/)
  })

  it('lists the items without a status, so the status gets written', async () => {
    renderPanel(report({
      items_without_status: [{ fqn: `${PID}::knowledge/note/i9`, title: 'KC-9 · no tag', status: 'unstated' }],
    }))
    await expand()

    const unstated = screen.getByTestId('items-without-status')
    expect(within(unstated).getByRole('link', { name: 'KC-9 · no tag' })).toHaveAttribute(
      'href', `/projects/${PID}/knowledge/note/i9`,
    )
  })

  it('lists a lagging status apart, as a note and not a break', async () => {
    renderPanel(report({ tested_but_not_implemented: ['R-KR-02'] }))
    await expand()

    expect(screen.getByTestId('status-lags')).toHaveTextContent('R-KR-02')
    expect(screen.getByRole('button', { name: /requirements/i })).not.toHaveTextContent(/break/i)
  })

  it('links each requirement to its entry and says what traces it', async () => {
    renderPanel(report())
    await expand()

    const link = screen.getByRole('link', { name: 'R-KR-01 · an edit raises a review' })
    expect(link).toHaveAttribute(
      'href', `/projects/${PID}/knowledge/decision/r1`,
    )
    const row = screen.getByTestId('requirement-R-KR-01')
    expect(row).toHaveTextContent('1 test')
    expect(row).toHaveTextContent('1 item')
  })

  it('marks a missing test or item only where graph-service named a break', async () => {
    renderPanel(report({ untested: ['R-KR-01'] }))
    await expand()

    const owed = within(screen.getByTestId('requirement-R-KR-01')).getByText('1 test')
    expect(owed).toHaveAttribute('data-break', 'true')
    // R-KR-02 is not built: no test is owed, so its "0 tests" is a fact, not a break.
    const notOwed = within(screen.getByTestId('requirement-R-KR-02')).getByText('0 tests')
    expect(notOwed).not.toHaveAttribute('data-break')
  })

  it('says untested is not measurable, and why, when graph-service could not decide it', async () => {
    const why = '2 files on the analysed default line were stored before test marks were read — a full analysis reads them'
    renderPanel(report({ untested_unknown: why }))

    const header = await screen.findByRole('button', { name: /requirements/i })
    expect(header).not.toHaveTextContent(/traced/i)
    expect(header).toHaveTextContent(/tests not read/i)
    await expand()

    const untested = screen.getByTestId('break-untested')
    expect(untested).toHaveTextContent('—')
    expect(untested).not.toHaveTextContent(/none/i)
    expect(untested).toHaveTextContent(why)
    // A test found is a fact; "no test found" is not, while files are unread.
    expect(screen.getByTestId('requirement-R-KR-01')).toHaveTextContent('1 test')
    const unknown = within(screen.getByTestId('requirement-R-KR-02')).getByText('— tests')
    expect(unknown).toHaveAttribute('title', expect.stringContaining(why))
    expect(screen.getByTestId('requirement-R-KR-02')).not.toHaveTextContent('0 tests')
  })

  it('says which files it could not read', async () => {
    renderPanel(report({ unreadable_files: ['tests/test_broken.py'] }))
    await expand()

    expect(screen.getByTestId('unreadable-files')).toHaveTextContent('tests/test_broken.py')
  })

  it('stays silent on a project without a spec', async () => {
    const { container } = renderPanel(report({ requirements: [], reason: 'no requirements' }))
    await new Promise((resolve) => setTimeout(resolve, 0))

    expect(container).toBeEmptyDOMElement()
  })

  it('speaks when tests name numbers and the project has no spec to hold them', async () => {
    renderPanel(report({
      requirements: [], reason: 'no requirements',
      unknown_references: [{ id: 'R-KR-99', path: 'tests/test_x.py', test: 'test_ghost', line: 9 }],
    }))

    expect(await screen.findByRole('button', { name: /requirements/i })).toHaveTextContent(/1 break/i)
  })
})
