import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { NodeDetailPanel } from './NodeDetailPanel'
import { shortFqn } from '../lib/fqn-labels'
import type { GraphEdge, GraphNode } from '@/types/api'

vi.mock('react-router', () => ({
  Link: ({ to, children }: { to: string; children: React.ReactNode }) => <a href={to}>{children}</a>,
}))

const NODE: GraphNode = {
  id: 'python_package/ai-council.graph_service',
  fqn: 'python_package/ai-council.graph_service',
  label: 'graph_service',
  node_type: 'PythonPackage',
  properties: { loc: 4200, nodeColor: '#3b82f6' },
}

const EDGES: GraphEdge[] = [
  {
    source: 'python_package/ai-council.api_gateway',
    target: NODE.fqn,
    edge_type: 'DEPENDS_ON',
    weight: 2,
  },
  {
    source: NODE.fqn,
    target: 'python_package/ai-council.shared',
    edge_type: 'DEPENDS_ON',
    weight: 5,
  },
]

function renderPanel(overrides: Partial<Parameters<typeof NodeDetailPanel>[0]> = {}) {
  const onFocus = vi.fn()
  render(
    <NodeDetailPanel
      node={NODE}
      edges={EDGES}
      projectId="proj-123"
      isFocused={false}
      onFocus={onFocus}
      onClose={vi.fn()}
      {...overrides}
    />,
  )
  return { onFocus }
}

describe('NodeDetailPanel', () => {
  it('splits the neighbours by direction', () => {
    renderPanel()
    expect(screen.getByText('Incoming (1)')).toBeInTheDocument()
    expect(screen.getByText('Outgoing (1)')).toBeInTheDocument()
  })

  it('makes each neighbour a way to keep going', () => {
    const { onFocus } = renderPanel()
    // Shown short, focused by the FULL identifier — the row is a control, and
    // what it displays must not become what it sends.
    fireEvent.click(screen.getByText('ai-council.shared'))
    expect(onFocus).toHaveBeenCalledWith('python_package/ai-council.shared')
  })

  it('strips the noise a reader cannot use from a neighbour row', () => {
    expect(shortFqn('a1000000-c4a5::python_package/ai-council.shared')).toBe('ai-council.shared')
    expect(shortFqn('python_package/ai-council.shared')).toBe('ai-council.shared')
    // Nothing to strip is not an error (control).
    expect(shortFqn('bare')).toBe('bare')
  })

  it('offers to centre on this node when it is not already the centre', () => {
    const { onFocus } = renderPanel()
    fireEvent.click(screen.getByRole('button', { name: /Focus here/ }))
    expect(onFocus).toHaveBeenCalledWith(NODE.fqn)
  })

  it('does not offer to centre on the node already at the centre (control)', () => {
    renderPanel({ isFocused: true })
    expect(screen.queryByRole('button', { name: /Focus here/ })).not.toBeInTheDocument()
  })

  it('links into the code browser by FQN', () => {
    renderPanel()
    expect(screen.getByText('View in code').closest('a')).toHaveAttribute(
      'href',
      `/projects/proj-123/code?fqn=${encodeURIComponent(NODE.fqn)}`,
    )
  })

  it('says an empty direction means nothing depends on it, not that it is unknown', () => {
    renderPanel({ edges: [] })
    expect(screen.getByText('Nothing depends on this.')).toBeInTheDocument()
    expect(screen.getByText('This depends on nothing here.')).toBeInTheDocument()
  })

  it('keeps rendering machinery out of the properties list', () => {
    renderPanel()
    expect(screen.getByText('loc')).toBeInTheDocument()
    // nodeColor is a canvas concern the panel injected — not a fact about the entity.
    expect(screen.queryByText('nodeColor')).not.toBeInTheDocument()
  })

  it('renders nothing without a node (control)', () => {
    const { container } = render(
      <NodeDetailPanel
        node={null}
        edges={EDGES}
        projectId="proj-123"
        isFocused={false}
        onFocus={vi.fn()}
        onClose={vi.fn()}
      />,
    )
    expect(container).toBeEmptyDOMElement()
  })
})
