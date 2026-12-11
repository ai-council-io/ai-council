import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { ProjectKnowledgeCard } from './ProjectKnowledgeCard'

const mockKnowledge = vi.fn()
const mockConventions = vi.fn()

vi.mock('@/features/knowledge/api/use-knowledge', () => ({
  useKnowledgeSummary: () => mockKnowledge(),
}))

vi.mock('@/features/conventions/api/use-conventions', () => ({
  useConventions: () => mockConventions(),
}))

vi.mock('react-router', () => ({
  Link: ({ children, to }: { children: React.ReactNode; to: string }) => (
    <a href={to}>{children}</a>
  ),
}))

describe('ProjectKnowledgeCard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockKnowledge.mockReturnValue({ data: { entries: [], total: 0, by_type: {} } })
    mockConventions.mockReturnValue({ data: { conventions: [], total: 0 } })
  })

  it('shows the entry total, the type breakdown and the convention count', () => {
    mockKnowledge.mockReturnValue({
      data: {
        entries: [],
        total: 312,
        by_type: { decision: 120, note: 90, diagram: 12, changelog: 90 },
      },
    })
    mockConventions.mockReturnValue({ data: { conventions: [], total: 47 } })

    render(<ProjectKnowledgeCard projectId="proj-1" />)

    expect(screen.getByText('312')).toBeInTheDocument()
    expect(screen.getByText('120')).toBeInTheDocument()
    expect(screen.getByText('decisions')).toBeInTheDocument()
    expect(screen.getByText('47')).toBeInTheDocument()
    expect(screen.getByText('conventions').closest('a')).toHaveAttribute(
      'href',
      '/projects/proj-1/conventions',
    )
  })

  it('omits types with no entries', () => {
    mockKnowledge.mockReturnValue({
      data: { entries: [], total: 5, by_type: { decision: 5 } },
    })
    render(<ProjectKnowledgeCard projectId="proj-1" />)
    expect(screen.getByText('decisions')).toBeInTheDocument()
    expect(screen.queryByText('diagrams')).not.toBeInTheDocument()
  })

  // An empty knowledge base is the normal starting state — say what fills it.
  it('invites the first entry when nothing is recorded', () => {
    render(<ProjectKnowledgeCard projectId="proj-1" />)
    expect(screen.getByText(/Nothing recorded yet/)).toBeInTheDocument()
  })
})
