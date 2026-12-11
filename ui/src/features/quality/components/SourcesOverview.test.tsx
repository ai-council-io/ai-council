import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { AnalysisSource } from '@/types/api'

const sourcesState: { sources: AnalysisSource[] } = { sources: [] }
vi.mock('@/features/analysis/api/use-analysis-sources', () => ({
  useAnalysisSources: () => ({ data: { sources: sourcesState.sources, total: sourcesState.sources.length } }),
}))

import { SourcesOverview } from './SourcesOverview'

const NATIVE: AnalysisSource = {
  source_id: 'ai-council', name: 'AI Council', kind: 'native', finding_count: 12,
}
const SONAR: AnalysisSource = {
  source_id: 'sonarqube', name: 'SonarQube', kind: 'external', edition: 'community',
  url: 'http://sonar:9000', finding_count: 491, covered_languages: ['python', 'go'],
}

beforeEach(() => {
  sourcesState.sources = []
})

describe('SourcesOverview (phase 2.4)', () => {
  it('renders nothing when only the native source exists (optionality)', () => {
    sourcesState.sources = [NATIVE]
    const { container } = render(<SourcesOverview projectId="p1" />)
    expect(container).toBeEmptyDOMElement()
  })

  it('lists native + external sources with metadata when an external exists', () => {
    sourcesState.sources = [NATIVE, SONAR]
    render(<SourcesOverview projectId="p1" />)
    expect(screen.getByText('Analysis Sources')).toBeInTheDocument()
    expect(screen.getByText('AI Council')).toBeInTheDocument()
    expect(screen.getByText('SonarQube')).toBeInTheDocument()
    expect(screen.getByText('community')).toBeInTheDocument()
    expect(screen.getByText('491')).toBeInTheDocument()
    // covered_languages rendered as friendly chips
    expect(screen.getByText('Python')).toBeInTheDocument()
    expect(screen.getByText('Go')).toBeInTheDocument()
  })

  it('shows a previously-unknown analyzer automatically (generic, no hardcode)', () => {
    const semgrep: AnalysisSource = {
      source_id: 'semgrep', name: 'Semgrep', kind: 'external', finding_count: 7,
    }
    sourcesState.sources = [NATIVE, semgrep]
    render(<SourcesOverview projectId="p1" />)
    expect(screen.getByText('Semgrep')).toBeInTheDocument()
    expect(screen.getByText('7')).toBeInTheDocument()
  })
})
