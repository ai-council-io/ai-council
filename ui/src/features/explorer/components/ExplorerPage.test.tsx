import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import ExplorerPage from './ExplorerPage'
import { labelFromFqn } from '../lib/fqn-labels'
import type { GraphDataResponse } from '@/types/api'

/**
 * The whole page is a function of the URL, so the URL is what these tests
 * drive. The one mocked boundary is the HTTP call (`use-graph`); everything
 * between the address bar and the canvas runs for real.
 *
 * The cases that matter are the three SILENCES. graph-service answers an
 * entity with no neighbours by returning that entity alone, and an unknown FQN
 * by returning nothing at all — and the product must not render those two, nor
 * an empty project, with the same words. That is what this page got wrong
 * before it was mounted: one message, "No data at Package level", for all
 * three.
 */

let mockSearch = ''
let setSearchParamsCalls: Array<{ params: URLSearchParams; opts?: { replace?: boolean } }> = []
let lastUseGraphParams: Record<string, unknown> | null = null
let mockUseGraphReturn: {
  data: GraphDataResponse | undefined
  isLoading: boolean
  error: unknown
} = { data: undefined, isLoading: false, error: null }

vi.mock('react-router', () => ({
  useParams: () => ({ id: 'proj-123' }),
  useSearchParams: () => [
    new URLSearchParams(mockSearch),
    (params: URLSearchParams, opts?: { replace?: boolean }) => {
      setSearchParamsCalls.push({ params, opts })
    },
  ],
  Link: ({ to, children }: { to: string; children: React.ReactNode }) => <a href={to}>{children}</a>,
}))

vi.mock('../api/use-graph', () => ({
  useGraph: (params: Record<string, unknown>) => {
    lastUseGraphParams = params
    return mockUseGraphReturn
  },
}))

vi.mock('react-cytoscapejs', () => ({
  default: ({ elements }: { elements: Array<{ data: Record<string, unknown>; classes?: string }> }) => (
    <div data-testid="cytoscape-graph">
      {elements.map((el, i) => (
        <span key={i} data-testid={`el-${el.data.id ?? i}`} data-classes={el.classes ?? ''}>
          {String(el.data.label ?? '')}
        </span>
      ))}
    </div>
  ),
}))

// What a linking screen puts in the URL…
const FOCUS_FQN = 'python_package/ai-council.graph_service'
// …and what graph-service resolves it to, which is what every node carries.
// They differ, and that difference is the defect this file now pins: comparing
// the URL against the payload marks nothing.
const RESOLVED_FQN = 'a1000000-0000-4000-8000-000000000001::python_package/ai-council.graph_service'

const withNeighbours: GraphDataResponse = {
  start_fqn: RESOLVED_FQN,
  nodes: [
    { id: RESOLVED_FQN, fqn: RESOLVED_FQN, label: 'graph_service', node_type: 'PythonPackage', properties: {} },
    {
      id: 'python_package/ai-council.shared',
      fqn: 'python_package/ai-council.shared',
      label: 'shared',
      node_type: 'PythonPackage',
      properties: {},
    },
  ],
  edges: [
    {
      source: RESOLVED_FQN,
      target: 'python_package/ai-council.shared',
      edge_type: 'DEPENDS_ON',
      weight: 3,
    },
  ],
}

/** What graph-service returns for an entity that exists and connects to
 *  nothing at this level — the start node, on its own, on purpose. */
const isolatedEntity: GraphDataResponse = {
  start_fqn: RESOLVED_FQN,
  nodes: [
    { id: RESOLVED_FQN, fqn: RESOLVED_FQN, label: 'graph_service', node_type: 'PythonPackage', properties: {} },
  ],
  edges: [],
}

const nothing: GraphDataResponse = { start_fqn: '', nodes: [], edges: [] }

beforeEach(() => {
  mockSearch = `start_fqn=${encodeURIComponent(FOCUS_FQN)}`
  setSearchParamsCalls = []
  lastUseGraphParams = null
  mockUseGraphReturn = { data: withNeighbours, isLoading: false, error: null }
})

describe('the question comes from the URL', () => {
  it('asks the API for exactly what the address says', () => {
    mockSearch = `start_fqn=${encodeURIComponent(FOCUS_FQN)}&level=class&depth=3`
    render(<ExplorerPage />)
    expect(lastUseGraphParams).toMatchObject({
      projectId: 'proj-123',
      level: 'class',
      depth: 3,
      startFqn: FOCUS_FQN,
    })
  })

  it('falls back to package / depth 2 when the address says nothing', () => {
    mockSearch = `start_fqn=${encodeURIComponent(FOCUS_FQN)}`
    render(<ExplorerPage />)
    expect(lastUseGraphParams).toMatchObject({ level: 'package', depth: 2 })
  })

  it('falls back rather than sending a garbage depth downstream', () => {
    mockSearch = `start_fqn=${encodeURIComponent(FOCUS_FQN)}&depth=not-a-number`
    render(<ExplorerPage />)
    expect(lastUseGraphParams).toMatchObject({ depth: 2 })
  })

  it('marks the node the SERVER named, not the one the URL asked for', () => {
    render(<ExplorerPage />)
    expect(screen.getByTestId('focus-badge')).toHaveTextContent('Focus: graph_service')
    // Measured live before this was fixed: the URL carried the short FQN, every
    // node carried the project-prefixed one, and nothing on the canvas was
    // marked — the entity the user asked about looked like any other node.
    expect(screen.getByTestId(`el-${RESOLVED_FQN}`)).toHaveAttribute('data-classes', 'focus-node')
  })

  it('marks nothing when the server names no centre (control)', () => {
    mockUseGraphReturn = {
      data: { ...withNeighbours, start_fqn: '' },
      isLoading: false,
      error: null,
    }
    render(<ExplorerPage />)
    expect(screen.getByTestId(`el-${RESOLVED_FQN}`)).toHaveAttribute('data-classes', '')
  })

  it('names the focused entity from the FQN before the graph arrives', () => {
    mockUseGraphReturn = { data: undefined, isLoading: true, error: null }
    render(<ExplorerPage />)
    expect(screen.getByTestId('focus-badge')).toHaveTextContent('Focus: graph_service')
  })

  it('offers depth while an entity is focused', () => {
    render(<ExplorerPage />)
    expect(screen.getByTestId('depth-selector')).toBeInTheDocument()
    expect(screen.getByTestId('focus-badge')).toBeInTheDocument()
  })

  it('offers neither depth nor a focus chip without one (control)', () => {
    mockSearch = ''
    render(<ExplorerPage />)
    expect(screen.queryByTestId('depth-selector')).not.toBeInTheDocument()
    expect(screen.queryByTestId('focus-badge')).not.toBeInTheDocument()
  })
})

describe('three silences, three answers', () => {
  it('draws the entity and says why it stands alone', () => {
    mockUseGraphReturn = { data: isolatedEntity, isLoading: false, error: null }
    render(<ExplorerPage />)

    // The entity EXISTS — showing it is the difference between "nothing
    // depends on this" and "this is not here".
    expect(screen.getByTestId('cytoscape-graph')).toBeInTheDocument()
    expect(screen.getByTestId('isolated-notice')).toHaveTextContent(
      /has no package-level connections within 2 hops/,
    )
  })

  it('says the entity is missing, and offers the way out', () => {
    mockUseGraphReturn = { data: nothing, isLoading: false, error: null }
    render(<ExplorerPage />)

    expect(screen.getByText(/No entity matches graph_service/)).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: 'Show the whole project' }),
    ).toBeInTheDocument()
    expect(screen.queryByTestId('cytoscape-graph')).not.toBeInTheDocument()
    expect(screen.queryByTestId('isolated-notice')).not.toBeInTheDocument()
  })

  it('says the level is empty when nothing was focused', () => {
    mockSearch = ''
    mockUseGraphReturn = { data: nothing, isLoading: false, error: null }
    render(<ExplorerPage />)

    expect(screen.getByText('Nothing to draw at package level')).toBeInTheDocument()
    expect(screen.queryByText(/No entity matches/)).not.toBeInTheDocument()
  })

  it('does not call an unfinished request empty', () => {
    mockUseGraphReturn = { data: undefined, isLoading: true, error: null }
    render(<ExplorerPage />)

    expect(screen.queryByText(/No entity matches/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Nothing to draw/)).not.toBeInTheDocument()
  })

  it('shows the failure instead of an empty canvas', () => {
    mockUseGraphReturn = { data: undefined, isLoading: false, error: new Error('gateway down') }
    render(<ExplorerPage />)

    expect(screen.getByText(/Failed to load graph: gateway down/)).toBeInTheDocument()
    expect(screen.queryByText(/No entity matches/)).not.toBeInTheDocument()
  })
})

describe('the round trip is written into history', () => {
  const lastCall = () => setSearchParamsCalls[setSearchParamsCalls.length - 1]

  it('reshapes the same question in place', () => {
    render(<ExplorerPage />)
    fireEvent.click(screen.getByRole('button', { name: 'Module' }))

    expect(lastCall().params.get('level')).toBe('module')
    expect(lastCall().params.get('start_fqn')).toBe(FOCUS_FQN)
    expect(lastCall().opts?.replace).toBe(true)
  })

  it('reshapes depth in place too', () => {
    render(<ExplorerPage />)
    fireEvent.click(screen.getByRole('button', { name: 'Depth 3' }))

    expect(lastCall().params.get('depth')).toBe('3')
    expect(lastCall().opts?.replace).toBe(true)
  })

  it('pushes when the focus is dropped, so Back returns to the entity', () => {
    render(<ExplorerPage />)
    fireEvent.click(screen.getByRole('button', { name: 'Clear focus' }))

    expect(lastCall().params.get('start_fqn')).toBeNull()
    // Depth only shapes a walk out of a centre, so it means nothing to the
    // whole-project view; level goes back to the package overview, because the
    // whole project drawn at class level is thousands of nodes.
    expect(lastCall().params.get('depth')).toBeNull()
    expect(lastCall().params.get('level')).toBeNull()
    expect(lastCall().opts?.replace).toBe(false)
  })
})

describe('labelFromFqn', () => {
  it('reads the tail a person would recognise', () => {
    expect(labelFromFqn('python_package/ai-council.graph_service')).toBe('graph_service')
    expect(labelFromFqn('file/ai-council/ui/src/app/router.tsx')).toBe('router.tsx')
    expect(labelFromFqn('bare-name')).toBe('bare-name')
  })

  it('reads an overload or a global PHP name without the suffix that tells it apart', () => {
    expect(labelFromFqn('java_function/app.Owner.getPet@6a453e6b')).toBe('getPet')
    expect(labelFromFqn('php_class/Popup_Picker@1a2b3c4d')).toBe('Popup_Picker')
    expect(labelFromFqn('python_function/app.notify@example')).toBe('notify@example')
  })
})

describe('what a missing call edge means (ADR-158)', () => {
  const kotlinNotBuilt = {
    language: 'kotlin',
    coverage: 'not_built' as const,
    note: 'kotlin: the analysis builds no call edges, so no call appears here for this language.',
  }

  it('says, beside a lone function, that its language builds no calls', () => {
    mockSearch = `start_fqn=${encodeURIComponent(FOCUS_FQN)}&level=function`
    mockUseGraphReturn = {
      data: { ...isolatedEntity, call_coverage: [kotlinNotBuilt] },
      isLoading: false,
      error: null,
    }
    render(<ExplorerPage />)

    expect(screen.getByTestId('call-coverage-notice')).toHaveTextContent('Kotlin: calls not built.')
  })

  it('stands beside an empty whole-project view, which is empty for exactly that reason', () => {
    mockSearch = 'level=function'
    mockUseGraphReturn = {
      data: { ...nothing, call_coverage: [kotlinNotBuilt] },
      isLoading: false,
      error: null,
    }
    render(<ExplorerPage />)

    expect(screen.getByText('Nothing to draw at function level')).toBeInTheDocument()
    expect(screen.getByTestId('call-coverage-notice')).toHaveTextContent('builds no call edges')
  })

  it('says nothing about calls at a level that reads none (control)', () => {
    render(<ExplorerPage />)

    expect(screen.queryByTestId('call-coverage-notice')).not.toBeInTheDocument()
  })
})
