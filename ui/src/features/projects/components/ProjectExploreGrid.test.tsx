import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { ProjectExploreGrid } from './ProjectExploreGrid'
import { openUi } from '@/app/extension'
import { appRoutes } from '@/app/router'
import { matchableRoutePaths, routeMatchesTarget } from '@/app/route-reachability'

const mockProjectStats = vi.fn()
const mockSmells = vi.fn()
const mockFindings = vi.fn()
const mockSources = vi.fn()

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

// The real module stays underneath: the route table below is built by it.
vi.mock('react-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('react-router')>()),
  Link: ({ children, to }: { children: React.ReactNode; to: string }) => (
    <a href={to}>{children}</a>
  ),
}))

describe('ProjectExploreGrid', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockProjectStats.mockReturnValue({
      data: {
        total_nodes: 100,
        nodes_by_type: { Class: 30, Function: 50, PythonPackage: 10, File: 10 },
      },
      isLoading: false,
    })
    mockSmells.mockReturnValue({ data: { smells: [], total: 0, by_severity: {} }, isLoading: false })
    mockFindings.mockReturnValue({
      data: { findings: [], total: 0, by_source: {}, by_severity: {} },
      isLoading: false,
    })
    mockSources.mockReturnValue({ data: { sources: [], total: 0 } })
  })

  it('describes each surface by what is inside it', () => {
    render(<ProjectExploreGrid projectId="proj-1" />)
    expect(screen.getByText('10 packages, 30 classes')).toBeInTheDocument()
    expect(screen.getByText('0 issues')).toBeInTheDocument()
  })

  // The issue count is the unified one (native smells + external findings),
  // the same number the Top Issues block shows.
  it('counts native smells and external findings together', () => {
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
      data: {
        sources: [{ source_id: 'sonarqube', name: 'SonarQube', kind: 'external', finding_count: 2 }],
        total: 1,
      },
    })

    render(<ProjectExploreGrid projectId="proj-1" />)
    expect(screen.getByText('3 issues')).toBeInTheDocument()
  })

  it('links every tile under the project', () => {
    const { container } = render(<ProjectExploreGrid projectId="proj-1" />)
    const hrefs = [...container.querySelectorAll('a')].map((a) => a.getAttribute('href'))
    expect(hrefs).toEqual([
      '/projects/proj-1/code',
      '/projects/proj-1/quality',
      '/projects/proj-1/compliance',
      '/projects/proj-1/chat',
    ])
  })

  // The Dependencies tile outlived its page (ADR-114) because the reachability gate
  // read only `<Link to=…>` / `navigate(…)` literals, and this grid holds its
  // addresses in data (`to={item.to}`). The gate reads `to:` properties too since
  // 2026-09-21; this test stays as the RENDERED check — it follows the hrefs the
  // grid actually puts on the page, which the gate's text reading cannot.
  it('links every tile to a page the router serves', () => {
    const routes = matchableRoutePaths(appRoutes(openUi))
    const { container } = render(<ProjectExploreGrid projectId="proj-1" />)
    const hrefs = [...container.querySelectorAll('a')].map((a) => a.getAttribute('href') ?? '')
    expect(hrefs.length).toBeGreaterThan(0)
    for (const href of hrefs) {
      expect(routes.some((p) => routeMatchesTarget(p, href)), `${href} matches no route`).toBe(true)
    }
  })

  it('would notice a tile whose page is gone (control)', () => {
    const routes = matchableRoutePaths(appRoutes(openUi))
    expect(routes.some((p) => routeMatchesTarget(p, '/projects/proj-1/dependencies'))).toBe(false)
  })
})
