import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { ProjectOverviewStats } from './ProjectOverviewStats'

// --- Mocks ---

const mockProjectStats = vi.fn()
const mockSmells = vi.fn()
const mockFindings = vi.fn()
const mockSources = vi.fn()
const mockHealthScore = vi.fn()

vi.mock('@/features/explorer/api/use-project-stats', () => ({
  useProjectStats: () => mockProjectStats(),
}))

vi.mock('@/features/quality/api/use-smells', () => ({
  useSmells: () => mockSmells(),
}))

vi.mock('@/features/quality/api/use-findings', () => ({
  useFindings: () => mockFindings(),
}))

vi.mock('@/features/analysis/api/use-analysis-sources', () => ({
  useAnalysisSources: () => mockSources(),
}))

vi.mock('@/features/projects/api/use-health-score', () => ({
  useHealthScore: () => mockHealthScore(),
}))

vi.mock('react-router', () => ({
  useParams: () => ({ id: 'proj-1' }),
  Link: ({ children, to, ...props }: { children: React.ReactNode; to: string; [k: string]: unknown }) => (
    <a href={to} {...props}>{children}</a>
  ),
}))

type Breakdown = {
  maintainability: number | null
  reliability: number | null
  security: number | null
  structure: number | null
  critical_issues: number
  critical_issues_not_current?: number
}

/** A health answer whose every dimension Council decided itself — the shape graph-service
 *  produces when no external source rated anything. */
function nativeHealth(score: number | null, color: string | null, breakdown: Breakdown) {
  const native = (value: number | null) => ({
    decided_by: value === null ? null : 'native', native: value, external: null,
  })
  return {
    score,
    color,
    breakdown: { critical_issues_not_current: 0, ...breakdown },
    provenance: {
      maintainability: native(breakdown.maintainability),
      reliability: native(breakdown.reliability),
      security: native(breakdown.security),
      structure: native(breakdown.structure),
    },
  }
}

const SHA = '0123456789abcdef0123456789abcdef01234567'

function sonar(rating: string, current: boolean | null, revision: string | null = SHA) {
  return {
    source: 'sonarqube', rating, value: 0, revision, current,
    analyzed_at: revision ? '2026-08-21T00:30:00+0000' : null,
    pulled_at: '2026-08-21T00:32:40.563Z',
    units: [],
  }
}

// --- Tests ---

describe('ProjectOverviewStats', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockProjectStats.mockReturnValue({
      data: { total_nodes: 100, nodes_by_type: { Class: 30, Function: 50, PythonPackage: 10, File: 10 } },
      isLoading: false,
    })
    mockSmells.mockReturnValue({
      data: { smells: [], total: 0, by_severity: {} },
      isLoading: false,
    })
    mockFindings.mockReturnValue({
      data: { findings: [], total: 0, by_source: {}, by_severity: {} },
      isLoading: false,
    })
    mockSources.mockReturnValue({ data: { sources: [], total: 0 } })
    mockHealthScore.mockReturnValue({ data: undefined })
  })

  it('shows health score when data is available', () => {
    mockHealthScore.mockReturnValue({
      data: nativeHealth(7.5, 'green', {
          maintainability: 0.8,
          reliability: 0.9,
          security: 0.7,
          structure: 1.0,
          critical_issues: 0,
        }),
    })

    render(<ProjectOverviewStats projectId="proj-1" onStartAnalysis={vi.fn()} />)

    expect(screen.getByTestId('health-score')).toBeInTheDocument()
    expect(screen.getByText('7.5')).toBeInTheDocument()
    expect(screen.getByText('Health Score')).toBeInTheDocument()
    expect(screen.getByText('80%')).toBeInTheDocument()   // maintainability
    expect(screen.getByText('90%')).toBeInTheDocument()   // reliability
    expect(screen.getByText('70%')).toBeInTheDocument()   // security
    expect(screen.getByText('100%')).toBeInTheDocument()  // structure
  })

  it('says which dimension nothing measured, and prints no number for it (2026-09-23)', () => {
    mockHealthScore.mockReturnValue({
      data: nativeHealth(8.4, 'green', {
          maintainability: 0.6,
          reliability: 1.0,
          security: null,
          structure: 1.0,
          critical_issues: 0,
        }),
    })

    render(<ProjectOverviewStats projectId="proj-1" onStartAnalysis={vi.fn()} />)

    expect(screen.getByTestId('health-dimension-security')).toHaveTextContent('not measured')
    expect(screen.getByTestId('health-dimension-maintainability')).toHaveTextContent('60%')
    expect(screen.queryByText('0%')).not.toBeInTheDocument()
    expect(screen.queryByText('NaN%')).not.toBeInTheDocument()
  })

  it('shows no score and no colour when nothing was measured', () => {
    mockHealthScore.mockReturnValue({
      data: nativeHealth(null, null, {
          maintainability: null,
          reliability: null,
          security: null,
          structure: null,
          critical_issues: 0,
        }),
    })

    render(<ProjectOverviewStats projectId="proj-1" onStartAnalysis={vi.fn()} />)

    const card = screen.getByTestId('health-score')
    expect(card).toHaveTextContent('Not measured')
    expect(card).toHaveTextContent('—')
    expect(card.innerHTML).not.toMatch(/text-(green|amber|red)-500/)
  })

  it('hides health score when no data', () => {
    mockHealthScore.mockReturnValue({ data: undefined })

    render(<ProjectOverviewStats projectId="proj-1" onStartAnalysis={vi.fn()} />)

    expect(screen.queryByTestId('health-score')).not.toBeInTheDocument()
  })

  it('shows yellow color for mid-range score', () => {
    mockHealthScore.mockReturnValue({
      data: nativeHealth(5.2, 'yellow', {
          maintainability: 0.5,
          reliability: 0.6,
          security: 0.4,
          structure: 0.5,
          critical_issues: 0,
        }),
    })

    render(<ProjectOverviewStats projectId="proj-1" onStartAnalysis={vi.fn()} />)

    expect(screen.getByText('5.2')).toBeInTheDocument()
  })

  it('shows red color for low score', () => {
    mockHealthScore.mockReturnValue({
      data: nativeHealth(2.1, 'red', {
          maintainability: 0.1,
          reliability: 0.2,
          security: 0.0,
          structure: 0.2,
          critical_issues: 4,
        }),
    })

    render(<ProjectOverviewStats projectId="proj-1" onStartAnalysis={vi.fn()} />)

    expect(screen.getByText('2.1')).toBeInTheDocument()
  })

  it('surfaces a weak Security dimension as a percentage', () => {
    // Security pulled to 0% (e.g. by an external E rating) must be visible.
    mockHealthScore.mockReturnValue({
      data: nativeHealth(3.0, 'red', {
          maintainability: 0.3,
          reliability: 0.5,
          security: 0.0,
          structure: 0.6,
          critical_issues: 1,
        }),
    })

    render(<ProjectOverviewStats projectId="proj-1" onStartAnalysis={vi.fn()} />)

    expect(screen.getByText('Security')).toBeInTheDocument()
    expect(screen.getByText('0%')).toBeInTheDocument()  // security
  })

  it('labels the structure percentage as packages outside DSM cyclic groups', () => {
    mockHealthScore.mockReturnValue({
      data: nativeHealth(8.0, 'green', {
          maintainability: 0.9,
          reliability: 0.85,
          security: 0.8,
          structure: 1.0,
          critical_issues: 0,
        }),
    })

    render(<ProjectOverviewStats projectId="proj-1" onStartAnalysis={vi.fn()} />)

    for (const label of ['Maintainability', 'Reliability', 'Security']) {
      expect(screen.getByText(label)).toBeInTheDocument()
    }
    const structure = screen.getByTestId('health-dimension-structure')
    expect(structure).toHaveTextContent('Packages outside DSM cyclic groups')
    expect(structure).toHaveTextContent('100%')
  })

  it('still renders key stats alongside health score', () => {
    mockHealthScore.mockReturnValue({
      data: nativeHealth(7.0, 'green', {
          maintainability: 0.7,
          reliability: 0.8,
          security: 0.75,
          structure: 0.9,
          critical_issues: 0,
        }),
    })

    render(<ProjectOverviewStats projectId="proj-1" onStartAnalysis={vi.fn()} />)

    expect(screen.getByTestId('health-score')).toBeInTheDocument()
    expect(screen.getByTestId('overview-stats')).toBeInTheDocument()
  })

  it('unifies native smells + external findings into the issue count, surfacing criticals', () => {
    mockSmells.mockReturnValue({
      data: {
        smells: [
          { type: 'god_class', severity: 'high', category: 'architecture', description: '', affected_entities: [] },
        ],
        total: 1,
        by_severity: { high: 1 },
      },
      isLoading: false,
    })
    mockFindings.mockReturnValue({
      data: {
        findings: [
          { source: 'sonarqube', rule_id: 'secrets:S6698', severity: 'critical', category: 'vulnerability', message: 'secret', file_path: 'a.py', line: 1 },
          { source: 'sonarqube', rule_id: 'python:S3776', severity: 'high', category: 'code_smell', message: 'complex', file_path: 'b.py', line: 2 },
        ],
        total: 2,
        by_source: { sonarqube: 2 },
        by_severity: { critical: 1, high: 1 },
      },
      isLoading: false,
    })
    mockSources.mockReturnValue({
      data: { sources: [{ source_id: 'sonarqube', name: 'SonarQube', kind: 'external', finding_count: 2 }], total: 1 },
    })

    render(<ProjectOverviewStats projectId="proj-1" onStartAnalysis={vi.fn()} />)

    // 1 native + 2 external = 3 unified issues; the Top Issues link reflects it.
    expect(screen.getByText('View all 3')).toBeInTheDocument()
    // The critical external vulnerability is surfaced explicitly, not buried.
    expect(screen.getByText('1 critical')).toBeInTheDocument()
    // Top issues mix sources by friendly label.
    expect(screen.getByText('God Classes')).toBeInTheDocument()
  })

  it('is unchanged for native-only projects (no external source = no findings)', () => {
    // Optionality: no analysis source, no findings → count is the native total,
    // no critical badge (native L8 never emits critical).
    mockSmells.mockReturnValue({
      data: {
        smells: [
          { type: 'god_class', severity: 'high', category: 'architecture', description: '', affected_entities: [] },
          { type: 'long_method', severity: 'medium', category: 'code', description: '', affected_entities: [] },
        ],
        total: 2,
        by_severity: { high: 1, medium: 1 },
      },
      isLoading: false,
    })

    render(<ProjectOverviewStats projectId="proj-1" onStartAnalysis={vi.fn()} />)

    expect(screen.getByText('View all 2')).toBeInTheDocument()
    expect(screen.queryByText(/critical/)).not.toBeInTheDocument()
  })

  describe('a dimension an external rating decided (2026-10-21)', () => {
    function withReliability(external: ReturnType<typeof sonar>, decidedBy = 'sonarqube', notCurrent = 0) {
      const health = nativeHealth(2.7, 'red', {
        maintainability: 0.51, reliability: decidedBy === 'native' ? 0.62 : 0, security: null, structure: 0.57,
        critical_issues: 9, critical_issues_not_current: notCurrent,
      })
      health.provenance.reliability = { decided_by: decidedBy, native: 0.62, external } as never
      mockHealthScore.mockReturnValue({ data: health })
      mockSources.mockReturnValue({ data: { sources: [{ source_id: 'sonarqube', name: 'SonarQube' }], total: 1 } })
      render(<ProjectOverviewStats projectId="proj-1" onStartAnalysis={vi.fn()} />)
      return screen.getByTestId('health-dimension-reliability')
    }

    it('shows the letter and the source, never a percentage of a rating', () => {
      const cell = withReliability(sonar('E', true))

      expect(cell).toHaveTextContent(/^ReliabilityESonarQube/)
      expect(cell).not.toHaveTextContent('0%')
      expect(cell).toHaveTextContent('AI Council 62%')
    })

    it('says plainly when the scan is of another commit, in a warning tone', () => {
      withReliability(sonar('E', false))

      const line = screen.getByText(/SonarQube scan of another commit \(0123456\)/)
      expect(line.className).toMatch(/text-amber-600/)
      expect(line).toHaveAttribute('title', SHA)
    })

    it('names an unknown commit as unknown, in a neutral tone', () => {
      withReliability(sonar('E', null, null))

      const line = screen.getByText(/SonarQube scan of an unknown commit, read/)
      expect(line.className).not.toMatch(/text-amber/)
    })

    it('says when the scan is of this very commit', () => {
      withReliability(sonar('E', true))

      expect(screen.getByText(/SonarQube scan of this commit, scanned/)).toBeInTheDocument()
    })

    it('shows the native share and the rating beside it when the native score decided', () => {
      const cell = withReliability(sonar('A', true), 'native')

      expect(cell).toHaveTextContent(/^Reliability62%/)
      expect(screen.getByTestId('health-provenance-reliability')).toHaveTextContent('SonarQube A')
    })

    it('counts the critical issues that come from a scan not of this commit', () => {
      withReliability(sonar('E', false), 'sonarqube', 7)

      expect(screen.getByTestId('health-critical-not-current')).toHaveTextContent(
        '7 of the 9 critical issues come from an external scan not confirmed for this commit',
      )
    })

    it('says "All" when every critical issue comes from such a scan, not "9 of the 9"', () => {
      withReliability(sonar('E', false), 'sonarqube', 9)

      expect(screen.getByTestId('health-critical-not-current')).toHaveTextContent(
        /^All 9 critical issues come from an external scan not confirmed for this commit$/,
      )
    })

    it('says nothing about the scan of a dimension no external source rated', () => {
      withReliability(sonar('E', false))

      expect(screen.queryByTestId('health-provenance-maintainability')).not.toBeInTheDocument()
      expect(screen.queryByTestId('health-critical-not-current')).not.toBeInTheDocument()
    })
  })
})
