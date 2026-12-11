import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { EntityDetailPanel } from './EntityDetailPanel'
import type { EntityContextResponse, UsagesResponse } from '@/types/api'

/**
 * "Find Usages" answers "who calls this?" — and in a language whose analysis builds no call edges,
 * "No usages found" is not "unused" (ADR-158). The HTTP hooks are the one mocked boundary; the panel,
 * its usages section and the notice run for real.
 */

vi.mock('react-router', () => ({ useNavigate: () => vi.fn() }))
vi.mock('@/components/common/ExplainPanel', () => ({ ExplainPanel: () => null }))

const KOTLIN_FN = 'p::kotlin_function/app.B.b'

const context: EntityContextResponse = {
  entity: { fqn: KOTLIN_FN, name: 'b', node_type: 'Function', properties: {}, file_path: 'app/B.kt', start_line: 4 },
  breadcrumb: [],
  dependencies: [],
  dependents: [],
  children: [],
  smells: [],
  patterns: [],
  arch_group: null,
  source_snippet: null,
}

vi.mock('../api/use-entity-context', () => ({
  useEntityContext: () => ({ data: context, isLoading: false }),
}))

let usages: UsagesResponse
vi.mock('../api/use-find-usages', () => ({
  useFindUsages: (projectId: string | undefined, fqn: string | null) =>
    projectId && fqn ? { data: usages, isLoading: false } : { data: undefined, isLoading: false },
}))

beforeEach(() => {
  usages = {
    target_fqn: KOTLIN_FN,
    usages: [],
    total: 0,
    call_coverage: [
      {
        language: 'kotlin',
        coverage: 'not_built',
        note: 'kotlin: the analysis builds no call edges, so no call appears here for this language.',
      },
    ],
  }
})

describe('Find Usages says what an empty answer means', () => {
  it('puts the language\'s coverage beside "No usages found"', () => {
    render(<EntityDetailPanel projectId="p" fqn={KOTLIN_FN} onNavigate={() => {}} />)

    fireEvent.click(screen.getByRole('button', { name: /Find Usages/ }))

    expect(screen.getByText('No usages found')).toBeInTheDocument()
    expect(screen.getByTestId('call-coverage-notice')).toHaveTextContent('Kotlin: calls not built.')
  })

  it('says nothing about calls for a target that is not code (control)', () => {
    usages = { target_fqn: 'p::table/owners', usages: [], total: 0, call_coverage: [] }
    render(<EntityDetailPanel projectId="p" fqn="p::table/owners" onNavigate={() => {}} />)

    fireEvent.click(screen.getByRole('button', { name: /Find Usages/ }))

    expect(screen.getByText('No usages found')).toBeInTheDocument()
    expect(screen.queryByTestId('call-coverage-notice')).not.toBeInTheDocument()
  })
})

describe('Find Usages marks a call drawn to candidates (ADR-197)', () => {
  it('tells a call the analysis could not pin to one overload from an exact one', () => {
    usages = {
      target_fqn: 'p::java_function/app.Owner.getPet@6a453e6b',
      usages: [
        {
          fqn: 'p::java_function/app.User.byOne', name: 'byOne', node_type: 'Function', edge_type: 'CALLS',
          provenance: 'INFERRED', candidates: 2, file_path: 'app/User.java', start_line: 7,
        },
        {
          fqn: 'p::java_function/app.User.byTwo', name: 'byTwo', node_type: 'Function', edge_type: 'CALLS',
          provenance: 'EXTRACTED', candidates: null, file_path: 'app/User.java', start_line: 9,
        },
      ],
      total: 2,
      call_coverage: [],
    }
    render(<EntityDetailPanel projectId="p" fqn="p::java_function/app.Owner.getPet@6a453e6b" onNavigate={() => {}} />)

    fireEvent.click(screen.getByRole('button', { name: /Find Usages/ }))

    const marks = screen.getAllByTestId('usage-candidates')
    expect(marks).toHaveLength(1)
    expect(marks[0]).toHaveTextContent('1 of 2 candidates')
    expect(marks[0].closest('button')).toHaveTextContent('byOne')
    expect(marks[0]).toHaveAttribute('title', expect.stringContaining('2 declarations'))
  })
})

describe('Dependents and Dependencies mark a call drawn to candidates (ADR-197)', () => {
  it('tells a caller the analysis drew to candidates from an exact one, on both lists', () => {
    const rows = [
      {
        fqn: 'p::java_function/app.User.byOne', name: 'byOne', edge_type: 'CALLS', internal: false,
        file_path: 'app/User.java', start_line: 7, candidates: 3,
      },
      {
        fqn: 'p::java_function/app.User.byTwo', name: 'byTwo', edge_type: 'CALLS', internal: false,
        file_path: 'app/User.java', start_line: 9, candidates: null,
      },
    ]
    context.dependents = rows
    context.dependencies = rows
    try {
      render(<EntityDetailPanel projectId="p" fqn={KOTLIN_FN} onNavigate={() => {}} />)

      const marks = screen.getAllByTestId('usage-candidates')
      expect(marks).toHaveLength(2)
      for (const mark of marks) {
        expect(mark).toHaveTextContent('1 of 3 candidates')
        expect(mark.closest('button')).toHaveTextContent('byOne')
      }
    } finally {
      context.dependents = []
      context.dependencies = []
    }
  })
})

describe('the panel bounds its width, so right-aligned marks stay on screen', () => {
  // A Radix ScrollArea viewport is display:table and grows to its widest child: in a narrow window
  // the panel came out 686 px wide inside a 555 px column, and the file path and the
  // "1 of N candidates" mark at the right of every listed row sat past the visible edge
  // (measured 2026-10-06). The panel scrolls itself, vertically only.
  it('scrolls in a plain box, not inside a Radix viewport', () => {
    const { container } = render(<EntityDetailPanel projectId="p" fqn={KOTLIN_FN} onNavigate={() => {}} />)

    expect(container.querySelector('[data-radix-scroll-area-viewport]')).toBeNull()
    const scroller = container.querySelector('[data-detail-scroll]')
    expect(scroller).not.toBeNull()
    expect(scroller).toHaveClass('overflow-y-auto', 'overflow-x-hidden')
  })
})
