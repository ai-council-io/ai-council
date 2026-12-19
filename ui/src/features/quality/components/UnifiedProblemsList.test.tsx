import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { toUnifiedProblems, type UnifiedProblem } from '../lib/unified-problems'

const searchState = { params: '' }
const setSearchParams = vi.fn()

vi.mock('react-router', () => ({
  Link: ({ children }: { children: React.ReactNode }) => <span>{children}</span>,
  useSearchParams: () => [new URLSearchParams(searchState.params), setSearchParams],
}))

import { UnifiedProblemsList } from './UnifiedProblemsList'

const problem = (over: Partial<UnifiedProblem>): UnifiedProblem => ({
  source: 'ai-council',
  sourceLabel: 'AI Council',
  sourceKind: 'native',
  severity: 'medium',
  category: 'code_smell',
  kind: 'long_method',
  label: 'Long Methods',
  message: 'Long method',
  title: '',
  origin: 'base',
  filePath: 'a.py',
  line: 1,
  affected: [],
  ...over,
})

const PROBLEMS: UnifiedProblem[] = [
  problem({ severity: 'critical', category: 'vulnerability', kind: 'secrets:S6698', sourceKind: 'external', source: 'sonarqube' }),
  problem({ severity: 'high', category: 'architecture', kind: 'god_component' }),
  problem({ severity: 'medium', category: 'code_smell', kind: 'long_method' }),
  problem({ severity: 'medium', category: 'code_smell', kind: 'large_file' }),
]

beforeEach(() => {
  searchState.params = ''
  setSearchParams.mockReset()
})

it('marks only the finding whose scan is of another commit', () => {
  const finding = {
    source: 'sonarqube', severity: 'high', category: 'bug', rule_id: 'S1',
    rule_name: null, message: null, file_path: 'file.py', line: 1,
    revision: '0123456789abcdef', analyzed_at: '2026-12-15T10:00:00Z',
  }
  const problems = toUnifiedProblems([], [
    { ...finding, current: false, rule_id: 'S1' },
    { ...finding, current: true, rule_id: 'S2' },
    { ...finding, current: null, revision: null, rule_id: 'S3' },
    { ...finding, rule_id: 'S4' },
  ], { sonarqube: 'SonarQube' })

  render(<UnifiedProblemsList projectId="p1" problems={problems} />)

  const [notice] = screen.getAllByText(/SonarQube scan of another commit \(0123456\)/)
  expect(notice).toHaveAttribute('title', finding.revision)
  expect(screen.getAllByText(/scan of another commit/)).toHaveLength(1)
})

describe('UnifiedProblemsList severity filter', () => {
  it('narrows the list to the selected severities', () => {
    searchState.params = 'severity=critical,high'
    render(<UnifiedProblemsList projectId="p1" problems={PROBLEMS} />)
    expect(screen.getByText('secrets:S6698')).toBeInTheDocument()
    expect(screen.getByText('god_component')).toBeInTheDocument()
    expect(screen.queryByText('long_method')).not.toBeInTheDocument()
  })

  it('writes the clicked severity to the URL, adding to the current selection', () => {
    searchState.params = 'severity=critical'
    render(<UnifiedProblemsList projectId="p1" problems={PROBLEMS} />)
    fireEvent.click(screen.getByRole('button', { name: /high/ }))
    const next = setSearchParams.mock.calls[0][0] as URLSearchParams
    expect(next.get('severity')).toBe('critical,high')
  })

  it('drops a severity that is clicked again', () => {
    searchState.params = 'severity=critical,high'
    render(<UnifiedProblemsList projectId="p1" problems={PROBLEMS} />)
    fireEvent.click(screen.getByRole('button', { name: /critical/ }))
    const next = setSearchParams.mock.calls[0][0] as URLSearchParams
    expect(next.get('severity')).toBe('high')
  })

  it('clears the filter from the All tile', () => {
    searchState.params = 'severity=critical'
    render(<UnifiedProblemsList projectId="p1" problems={PROBLEMS} />)
    fireEvent.click(screen.getByRole('button', { name: /All severities/ }))
    const next = setSearchParams.mock.calls[0][0] as URLSearchParams
    expect(next.get('severity')).toBeNull()
  })

  it('cross-filters the facets: category counts follow severity and vice versa', () => {
    searchState.params = 'severity=medium'
    const { unmount } = render(<UnifiedProblemsList projectId="p1" problems={PROBLEMS} />)
    // Only the two medium code smells remain — the other chips stay, reading 0.
    expect(screen.getByRole('button', { name: 'Code Smells (2)' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Vulnerabilities (0)' })).toBeInTheDocument()
    unmount()

    searchState.params = 'category=code_smell'
    render(<UnifiedProblemsList projectId="p1" problems={PROBLEMS} />)
    // Severity tiles now describe the code-smell pile only: 2 medium, no critical.
    expect(screen.getByRole('button', { name: 'medium (2)' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'critical (0)' })).toBeInTheDocument()
  })

  it('renders the list in slices so a big project stays interactive', () => {
    const many = Array.from({ length: 250 }, (_, i) =>
      problem({ kind: `rule-${i}`, message: `issue ${i}` }),
    )
    render(<UnifiedProblemsList projectId="p1" problems={many} />)
    expect(screen.getByText('rule-99')).toBeInTheDocument()
    expect(screen.queryByText('rule-100')).not.toBeInTheDocument()
    expect(screen.getByText('Showing 100 of 250')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Show 100 more/ }))
    expect(screen.getByText('rule-100')).toBeInTheDocument()
    expect(screen.getByText('Showing 200 of 250')).toBeInTheDocument()
  })

  it('drops the reveal back to the first slice when the filter changes', () => {
    const many = Array.from({ length: 250 }, (_, i) =>
      problem({ kind: `rule-${i}`, severity: i < 150 ? 'high' : 'medium' }),
    )
    const { rerender } = render(<UnifiedProblemsList projectId="p1" problems={many} />)
    fireEvent.click(screen.getByRole('button', { name: /Show 100 more/ }))
    expect(screen.getByText('Showing 200 of 250')).toBeInTheDocument()

    searchState.params = 'severity=high'
    rerender(<UnifiedProblemsList projectId="p1" problems={many} />)
    expect(screen.getByText('Showing 100 of 150')).toBeInTheDocument()
  })

  it('offers a way out when the filters exclude everything', () => {
    searchState.params = 'category=vulnerability&severity=medium'
    render(<UnifiedProblemsList projectId="p1" problems={PROBLEMS} />)
    expect(screen.getByTestId('no-matching-issues')).toBeInTheDocument()
    // The active-but-empty facets stay on screen, so the filter is never invisible.
    expect(screen.getByRole('button', { name: 'Vulnerabilities (0)' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'medium (0)' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Clear filters/ }))
    const next = setSearchParams.mock.calls[0][0] as URLSearchParams
    expect(next.get('severity')).toBeNull()
    expect(next.get('category')).toBeNull()
  })
})

describe('a problem with nowhere to point', () => {
  // Measured through the endpoints the feed calls, 2026-09-02: 292 native
  // smells on one live project carry neither a file_path nor an affected entity,
  // and rendered with NOTHING where a location goes.
  //
  // The first measurement said 958 and counted graph NODES lacking file_path.
  // That answered a different question: the 665 external findings among them
  // never reach this component, and every placeless smell on ai_council carries
  // an entity and falls back to a link. Kept as a note because the wrong number
  // also picked the wrong project to look at — ai_council has zero blank rows,
  // so a browser check there would have found nothing and proved nothing.
  //
  // A blank slot is not "no problem here" — it reads as one. It also collapses
  // three different situations into the same pixels: a problem legitimately
  // about the whole project, one that had a place and lost it, and one whose
  // producer never recorded a location.
  const placeless = problem({
    kind: 'project_level', filePath: null, line: null, affected: [],
  })

  it('says the location is missing instead of rendering nothing', () => {
    render(<UnifiedProblemsList projectId="p1" problems={[placeless]} />)

    expect(screen.getByText('project_level')).toBeInTheDocument()
    expect(screen.getByText(/no location recorded/i)).toBeInTheDocument()
  })

  it('does not claim a reason the data cannot support', () => {
    // "Applies to the whole project" and "the producer forgot" are
    // indistinguishable in today's data, so the row must not pick one. The
    // honest statement is that nothing was recorded.
    render(<UnifiedProblemsList projectId="p1" problems={[placeless]} />)

    const note = screen.getByText(/no location recorded/i)
    expect(note.textContent).not.toMatch(/whole project|entire|applies to/i)
  })

  it('offers no link, because there is nothing to open', () => {
    // The discriminating check against "render the same element, greyed out":
    // a located row is a Link into the code browser, and a placeless one must
    // not look clickable — a dead link on a dense list is worse than a label.
    const { container } = render(
      <UnifiedProblemsList projectId="p1" problems={[placeless]} />,
    )
    const note = screen.getByText(/no location recorded/i)

    expect(note.closest('a')).toBeNull()
    expect(container.querySelector('a')).toBeNull()
  })

  it('still renders a located row as a link', () => {
    // The positive control. Without it, deleting the location renderer
    // altogether would pass every assertion above.
    render(<UnifiedProblemsList projectId="p1" problems={[problem({})]} />)

    expect(screen.getByText(/a\.py/)).toBeInTheDocument()
    expect(screen.queryByText(/no location recorded/i)).not.toBeInTheDocument()
  })
})

describe('a review finding in the list (ADR-162)', () => {
  const REVIEW = problem({
    source: 'model', sourceLabel: 'AI review', sourceKind: 'review', severity: 'high',
    category: 'ai_review', kind: 'security', label: 'Security',
    title: 'Shell string interpolation in tar commands is a command-injection footgun',
    message: 'Both pack and unpack build a shell command line by f-string interpolation.',
    origin: 'branch', filePath: 'src/git_test_cli/archive.py', line: 7,
  })

  it('is headed by the reviewer’s title, with its judgement under it and its source named', () => {
    render(<UnifiedProblemsList projectId="p1" problems={[REVIEW]} branch="review/x" />)

    const title = screen.getByText('Shell string interpolation in tar commands is a command-injection footgun')
    expect(title.tagName).toBe('P')
    expect(screen.getByText(/Both pack and unpack/).closest('.line-clamp-2')).not.toBeNull()
    expect(screen.getByText('AI review')).toBeInTheDocument()
    expect(screen.getByText('security')).toBeInTheDocument()
  })

  it('says it was read on the branch, naming it', () => {
    render(<UnifiedProblemsList projectId="p1" problems={[REVIEW]} branch="review/x" />)

    expect(screen.getByTitle(/read on review\/x/i).textContent).toContain('review/x')
  })

  it('a base row carries no branch mark, even on a branch read', () => {
    render(<UnifiedProblemsList projectId="p1" problems={[problem({})]} branch="review/x" />)

    expect(screen.queryByTitle(/read on review\/x/i)).toBeNull()
  })
})
