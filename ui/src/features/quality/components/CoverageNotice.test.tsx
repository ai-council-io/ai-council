import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { AnalysisSource, Project } from '@/types/api'

const projectState: { project: Project | undefined } = { project: undefined }
vi.mock('@/features/projects/api/use-project', () => ({
  useProject: () => ({ data: projectState.project }),
}))

import { CoverageNotice } from './CoverageNotice'

function src(over: Partial<AnalysisSource> = {}): AnalysisSource {
  return {
    source_id: 'sonarqube', name: 'SonarQube', kind: 'external',
    edition: 'community', finding_count: 0, ...over,
  }
}
function proj(languages: string[]): Project {
  return {
    id: 'p1', name: 'demo', repository_url: null, languages,
    description: null,
  }
}

beforeEach(() => {
  projectState.project = undefined
})

describe('CoverageNotice', () => {
  it('warns about project languages the source does not cover (friendly labels)', () => {
    projectState.project = proj(['python', 'cpp', 'c'])
    render(<CoverageNotice source={src({ covered_languages: ['python', 'go'] })} projectId="p1" />)
    const notice = screen.getByText(/does not analyze/)
    expect(notice.textContent).toContain('C++')
    expect(notice.textContent).toContain('not covered by this source')
    expect(screen.getByText('SonarQube')).toBeInTheDocument()
  })

  it('renders nothing when the project is fully covered', () => {
    projectState.project = proj(['python'])
    const { container } = render(
      <CoverageNotice source={src({ covered_languages: ['python', 'go'] })} projectId="p1" />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('renders nothing when coverage is unknown (empty covered_languages)', () => {
    projectState.project = proj(['cpp'])
    const { container } = render(
      <CoverageNotice source={src({ covered_languages: [] })} projectId="p1" />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('renders nothing when covered_languages is undefined', () => {
    projectState.project = proj(['cpp'])
    const { container } = render(<CoverageNotice source={src()} projectId="p1" />)
    expect(container).toBeEmptyDOMElement()
  })
})
