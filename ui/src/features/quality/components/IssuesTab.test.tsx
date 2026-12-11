import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import type { AnalysisSource } from '@/types/api'

const sourcesState: { sources: AnalysisSource[] } = { sources: [] }
const searchState = { params: '' }
const setSearchParams = vi.fn()

vi.mock('react-router', () => ({
  useParams: () => ({ id: 'p1' }),
  useSearchParams: () => [new URLSearchParams(searchState.params), setSearchParams],
}))
vi.mock('@/features/analysis/api/use-analysis-sources', () => ({
  useAnalysisSources: () => ({ data: { sources: sourcesState.sources, total: sourcesState.sources.length } }),
}))
vi.mock('../api/use-smells', () => ({
  useSmells: () => ({
    data: {
      smells: [
        { type: 'god_class', severity: 'high', category: 'architecture', description: 'God class', affected_entities: [] },
      ],
      total: 1,
      by_severity: { high: 1 },
    },
  }),
}))
const SONAR_FINDING = {
  source: 'sonarqube', rule_id: 'python:S3776', rule_name: null, severity: 'high',
  category: 'code_smell', message: 'complex', file_path: 'a.py', line: 1,
}
/** A review finding as `/findings?branch=` answers it (measured 2026-09-24, git_test). */
const REVIEW_FINDING = {
  source: 'model', rule_id: 'security', rule_name: null, severity: 'high', category: 'security',
  title: 'Shell string interpolation in tar commands is a command-injection footgun',
  message: 'Both pack and unpack build a shell command line.', origin: 'branch',
  file_path: 'src/git_test_cli/archive.py', line: 7,
}
const findingsState: { findings: object[]; bySource: Record<string, number>; asked: string[] } = {
  findings: [SONAR_FINDING], bySource: { sonarqube: 12 }, asked: [],
}
vi.mock('../api/use-findings', () => ({
  useFindings: (_projectId: string, branch: string) => {
    findingsState.asked.push(branch)
    return {
      data: {
        findings: findingsState.findings,
        total: Object.values(findingsState.bySource).reduce((a, b) => a + b, 0),
        by_source: findingsState.bySource,
        by_severity: {},
      },
    }
  },
}))
vi.mock('@/features/branches/components/BranchPicker', () => ({
  BranchPicker: (props: { value: string; onChange: (b: string) => void }) => (
    <select data-testid="branch-picker" value={props.value} onChange={(e) => props.onChange(e.target.value)}>
      <option value="">Default branch</option>
      <option value="review/x">review/x</option>
    </select>
  ),
}))
vi.mock('./NativeSmells', () => ({
  NativeSmells: () => <div data-testid="native-smells-mock">native</div>,
}))
vi.mock('./CoverageNotice', () => ({ CoverageNotice: () => null }))
// Capture the problems the unified list receives, to assert source filtering.
const unifiedSpy = vi.fn()
vi.mock('./UnifiedProblemsList', () => ({
  UnifiedProblemsList: (props: { problems: { source: string }[] }) => {
    unifiedSpy(props.problems)
    return <div data-testid="unified-problems-mock">{props.problems.length} problems</div>
  },
}))

import { IssuesTab } from './IssuesTab'

const NATIVE: AnalysisSource = { source_id: 'ai-council', name: 'AI Council', kind: 'native', finding_count: 0 }
const SONAR: AnalysisSource = { source_id: 'sonarqube', name: 'SonarQube', kind: 'external', finding_count: 12 }

beforeEach(() => {
  sourcesState.sources = []
  searchState.params = ''
  setSearchParams.mockReset()
  unifiedSpy.mockReset()
  findingsState.findings = [SONAR_FINDING]
  findingsState.bySource = { sonarqube: 12 }
  findingsState.asked = []
})

describe('IssuesTab unified problems (phase 6)', () => {
  it('renders native only — no source filter — when there is no external source', () => {
    sourcesState.sources = [NATIVE]
    render(<IssuesTab />)
    expect(screen.getByTestId('native-smells-mock')).toBeInTheDocument()
    expect(screen.queryByText('Source:')).not.toBeInTheDocument()
    expect(screen.queryByTestId('unified-problems-mock')).not.toBeInTheDocument()
  })

  it('shows the source filter + ONE unified list (not side-by-side) with external source', () => {
    sourcesState.sources = [NATIVE, SONAR]
    render(<IssuesTab />)
    expect(screen.getByText('Source:')).toBeInTheDocument()
    expect(screen.getByText('SonarQube (12)')).toBeInTheDocument()
    expect(screen.getByTestId('unified-problems-mock')).toBeInTheDocument()
    expect(screen.queryByTestId('native-smells-mock')).not.toBeInTheDocument()
    // "All": both the native smell and the external finding reach the list.
    expect(unifiedSpy).toHaveBeenCalled()
    const problems = unifiedSpy.mock.calls.at(-1)![0] as { source: string }[]
    expect(problems.map((p) => p.source).sort()).toEqual(['ai-council', 'sonarqube'])
  })

  it('narrows the unified list to one source when its chip is selected', () => {
    sourcesState.sources = [NATIVE, SONAR]
    searchState.params = 'source=sonarqube'
    render(<IssuesTab />)
    expect(screen.getByTestId('unified-problems-mock')).toBeInTheDocument()
    const problems = unifiedSpy.mock.calls.at(-1)![0] as { source: string }[]
    expect(problems.map((p) => p.source)).toEqual(['sonarqube'])
  })

  it('clicking a source chip updates the source param and resets category', () => {
    sourcesState.sources = [NATIVE, SONAR]
    searchState.params = 'category=code_smell'
    render(<IssuesTab />)
    fireEvent.click(screen.getByText('SonarQube (12)'))
    expect(setSearchParams).toHaveBeenCalled()
    const next = setSearchParams.mock.calls[0][0] as URLSearchParams
    expect(next.get('source')).toBe('sonarqube')
    expect(next.get('category')).toBeNull()
  })
})

describe('IssuesTab read on a branch (ADR-162)', () => {
  it('reads the findings on the branch the URL names, and the picker shows it', () => {
    sourcesState.sources = [NATIVE, SONAR]
    searchState.params = 'branch=review/x'
    render(<IssuesTab />)

    expect(findingsState.asked.at(-1)).toBe('review/x')
    expect((screen.getByTestId('branch-picker') as HTMLSelectElement).value).toBe('review/x')
  })

  it('reads the base when the URL names no branch', () => {
    sourcesState.sources = [NATIVE, SONAR]
    render(<IssuesTab />)

    expect(findingsState.asked.at(-1)).toBe('')
  })

  it('choosing a branch writes it to the URL and drops the filters that may not exist there', () => {
    sourcesState.sources = [NATIVE, SONAR]
    searchState.params = 'source=sonarqube&category=code_smell&severity=high'
    render(<IssuesTab />)
    fireEvent.change(screen.getByTestId('branch-picker'), { target: { value: 'review/x' } })

    const next = setSearchParams.mock.calls[0][0] as URLSearchParams
    expect(next.get('branch')).toBe('review/x')
    expect(next.get('source')).toBeNull()
    expect(next.get('category')).toBeNull()
    expect(next.get('severity')).toBeNull()
  })

  it('shows review findings in one list even with no external source, under their own source chip', () => {
    sourcesState.sources = [NATIVE]
    searchState.params = 'branch=review/x'
    findingsState.findings = [REVIEW_FINDING]
    findingsState.bySource = { model: 1 }
    render(<IssuesTab />)

    expect(screen.getByTestId('unified-problems-mock')).toBeInTheDocument()
    expect(screen.queryByTestId('native-smells-mock')).not.toBeInTheDocument()
    expect(screen.getByText('AI review (1)')).toBeInTheDocument()
    const problems = unifiedSpy.mock.calls.at(-1)![0] as { source: string }[]
    expect(problems.map((p) => p.source).sort()).toEqual(['ai-council', 'model'])
  })

  it('narrows to the review findings when their chip is chosen', () => {
    sourcesState.sources = [NATIVE, SONAR]
    searchState.params = 'branch=review/x&source=model'
    findingsState.findings = [SONAR_FINDING, REVIEW_FINDING]
    findingsState.bySource = { sonarqube: 12, model: 1 }
    render(<IssuesTab />)

    const problems = unifiedSpy.mock.calls.at(-1)![0] as { source: string }[]
    expect(problems.map((p) => p.source)).toEqual(['model'])
  })

  it('keeps the picker on the native-only view, so a branch with review findings can be reached', () => {
    sourcesState.sources = [NATIVE]
    findingsState.findings = []
    findingsState.bySource = {}
    render(<IssuesTab />)

    expect(screen.getByTestId('native-smells-mock')).toBeInTheDocument()
    expect(screen.getByTestId('branch-picker')).toBeInTheDocument()
  })

  it('says what a branch read shows, naming the branch', () => {
    sourcesState.sources = [NATIVE, SONAR]
    searchState.params = 'branch=review/x'
    render(<IssuesTab />)

    expect(screen.getByText(/review findings on/i).textContent).toContain('review/x')
  })
})
