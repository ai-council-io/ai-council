import { describe, it, expect, vi, beforeEach } from 'vitest'
import type { ReactNode } from 'react'
import { fireEvent, render, screen } from '@testing-library/react'
import type { AnalysisSource, MeasureItem, MetricsDashboardResponse } from '@/types/api'

const measuresState: { by_source: Record<string, MeasureItem[]>; total: number } = {
  by_source: {},
  total: 0,
}
const sourcesState: { sources: AnalysisSource[] } = { sources: [] }
const EMPTY_DASHBOARD: MetricsDashboardResponse = {
  quality_scores: [],
  fitness_functions: [],
  fitness_summary: {},
  conventions: null,
}
const qualityState: { data: MetricsDashboardResponse } = { data: EMPTY_DASHBOARD }

vi.mock('react-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('react-router')>()),
  useParams: () => ({ id: 'p1' }),
  useNavigate: () => vi.fn(),
  Link: ({ to, children }: { to: string; children: ReactNode }) => (
    <a href={to}>{children}</a>
  ),
}))
vi.mock('../api/use-quality-scores', () => ({
  useQualityScores: () => ({ data: qualityState.data, isLoading: false, error: null }),
}))
vi.mock('../api/use-measures', () => ({
  useMeasures: () => ({ data: { by_source: measuresState.by_source, total: measuresState.total, analyses: {} } }),
}))
vi.mock('@/features/projects/api/use-health-score', () => ({
  useHealthScore: () => ({ data: undefined }),
}))
vi.mock('@/features/analysis/api/use-analysis-sources', () => ({
  useAnalysisSources: () => ({ data: { sources: sourcesState.sources, total: sourcesState.sources.length } }),
}))
vi.mock('./ExternalMeasures', () => ({
  ExternalMeasures: ({ source }: { source: AnalysisSource }) => (
    <div data-testid="external-measures-mock">{source.name}</div>
  ),
}))

import { MetricsTab } from './MetricsTab'

beforeEach(() => {
  measuresState.by_source = {}
  measuresState.total = 0
  sourcesState.sources = []
  qualityState.data = EMPTY_DASHBOARD
})

describe('MetricsTab external measures (phase 2.2.b.2)', () => {
  it('shows the empty state and no external panel when nothing is available', () => {
    render(<MetricsTab />)
    expect(screen.getByText('No metrics data')).toBeInTheDocument()
    expect(screen.queryByTestId('external-measures-mock')).not.toBeInTheDocument()
  })

  it('renders an external panel per source (with resolved name) when measures exist', () => {
    measuresState.by_source = { sonarqube: [{ metric_key: 'coverage', value: '70', unit: null }] }
    measuresState.total = 1
    sourcesState.sources = [
      { source_id: 'sonarqube', name: 'SonarQube', kind: 'external', finding_count: 0 },
    ]
    render(<MetricsTab />)
    // external measures present → not the "No metrics data" empty state
    expect(screen.queryByText('No metrics data')).not.toBeInTheDocument()
    expect(screen.getByTestId('external-measures-mock')).toHaveTextContent('SonarQube')
  })
})

describe('MetricsTab: a score nothing measured is not a zero (2026-09-23)', () => {
  it('shows a convention nothing could measure as "Not measured", a real zero as 0%', () => {
    qualityState.data = {
      ...EMPTY_DASHBOARD,
      conventions: {
        type_hint_coverage: null,
        type_hint_measured: 0,
        docstring_coverage: 0,
        docstring_applicable: 12,
        naming_style_score: 0.95,
        naming_judged: 1400,
      },
    }
    render(<MetricsTab />)
    expect(screen.getByText('Not measured')).toBeInTheDocument()
    expect(screen.getByText('nothing here could be measured')).toBeInTheDocument()
    expect(screen.getByText('0%')).toBeInTheDocument()
    expect(screen.getByText('over 12 public entities')).toBeInTheDocument()
    expect(screen.getByText(/over 1[,\u00a0\s.]?400 names/)).toBeInTheDocument()
  })

  it('shows a fitness check nothing could measure without a number', () => {
    qualityState.data = {
      ...EMPTY_DASHBOARD,
      fitness_functions: [
        {
          name: 'Type hint coverage >= 80%',
          quality_attribute: 'maintainability.analysability',
          threshold: '>= 0.8',
          current_value: null,
          status: 'not_measured',
          severity: 'medium',
        },
      ],
      fitness_summary: { pass: 0, warning: 0, fail: 0, not_measured: 1 },
    }
    render(<MetricsTab />)
    expect(screen.getByText('1 not measured')).toBeInTheDocument()
    expect(screen.getByText('not measured', { selector: 'span.italic' })).toBeInTheDocument()
    expect(screen.queryByText('null')).not.toBeInTheDocument()
  })
})

describe('MetricsTab: what an ISO score stands on (2026-09-23)', () => {
  // The rows as graph-service sends them: the attribute's own score is the row whose
  // sub_attribute is the STRING 'overall' (L9 writes it so), never null.
  const scores = (overrides: Partial<Record<string, unknown>> = {}) => ({
    ...EMPTY_DASHBOARD,
    quality_scores: [
      {
        attribute: 'reliability',
        sub_attribute: 'overall',
        score: 0.88,
        evidence: { basis: '1 of 8 production packages is named by an architecture smell' },
      },
      {
        attribute: 'security',
        sub_attribute: 'overall',
        score: null,
        evidence: { reason: 'no native security analysis; a connected source measures it' },
      },
      ...(overrides.extra as MetricsDashboardResponse['quality_scores'] | undefined ?? []),
    ],
  })

  it("reads the 'overall' row as the attribute's own score, not as one of its parts", () => {
    qualityState.data = scores()
    render(<MetricsTab />)
    expect(screen.getByText('88%')).toBeInTheDocument()
    fireEvent.click(screen.getByText('reliability'))
    expect(screen.queryByText('overall')).not.toBeInTheDocument()
  })

  it('says what a score stands on, and why an attribute has none', () => {
    qualityState.data = scores()
    render(<MetricsTab />)
    expect(screen.getByText('1 of 8 production packages is named by an architecture smell')).toBeInTheDocument()
    expect(screen.getByText('no native security analysis; a connected source measures it')).toBeInTheDocument()
  })
})
