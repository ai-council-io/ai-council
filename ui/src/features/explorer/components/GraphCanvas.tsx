import { useRef, useCallback, useEffect } from 'react'
import CytoscapeComponent from 'react-cytoscapejs'
import type cytoscape from 'cytoscape'
import { graphStyles, nodeColor } from '../lib/graph-styles'
import type { LayoutOptions } from 'cytoscape'
import type { GraphNode, GraphEdge } from '@/types/api'

interface GraphCanvasProps {
  nodes: GraphNode[]
  edges: GraphEdge[]
  layout: LayoutOptions
  onNodeClick?: (node: GraphNode) => void
  /** Re-centre on a neighbour — the drill-down gesture of this graph. */
  onNodeDoubleClick?: (node: GraphNode) => void
  /** FQN of the entity this view is centred on, marked so it stands out. */
  focusFqn?: string | null
  /** Change this to force Cytoscape to fully remount (e.g. on level switch) */
  instanceKey?: string
  /** Hands the instance to the page so toolbar actions (Fit) can drive it. */
  onCyReady?: (cy: cytoscape.Core) => void
}

function toCytoscapeElements(nodes: GraphNode[], edges: GraphEdge[], focusFqn?: string | null) {
  const cyNodes = nodes.map((n) => ({
    data: {
      id: n.id,
      label: n.label,
      fqn: n.fqn,
      node_type: n.node_type,
      ...n.properties,
      // Colour travels as data so the stylesheet decides it once, instead of
      // every canvas re-deriving it imperatively after mount.
      nodeColor: nodeColor(n.node_type),
    },
    classes: focusFqn && n.fqn === focusFqn ? 'focus-node' : undefined,
  }))

  const cyEdges = edges
    .filter((e) => nodes.some((n) => n.id === e.source) && nodes.some((n) => n.id === e.target))
    .map((e, i) => ({
      data: {
        id: `e-${i}`,
        source: e.source,
        target: e.target,
        edge_type: e.edge_type,
        weight: e.weight,
      },
    }))

  return [...cyNodes, ...cyEdges]
}

export function GraphCanvas({
  nodes,
  edges,
  layout,
  onNodeClick,
  onNodeDoubleClick,
  focusFqn,
  instanceKey,
  onCyReady,
}: GraphCanvasProps) {
  const cyRef = useRef<cytoscape.Core | null>(null)

  const handleCyReady = useCallback(
    (cy: cytoscape.Core) => {
      cyRef.current = cy
      onCyReady?.(cy)

      const read = (evt: cytoscape.EventObject): GraphNode => {
        const data = evt.target.data()
        return {
          id: data.id,
          fqn: data.fqn,
          label: data.label,
          node_type: data.node_type,
          properties: { ...data },
        }
      }

      cy.on('tap', 'node', (evt) => onNodeClick?.(read(evt)))
      cy.on('dbltap', 'node', (evt) => onNodeDoubleClick?.(read(evt)))

      // "Centred on this entity" is the promise the entity panel makes when it
      // sends someone here, and fitting the whole neighbourhood is not that: it
      // shows the shape of the surroundings and leaves the subject somewhere
      // inside the crowd. Bound to layoutstop rather than a timer because the
      // canvas runs more than one layout and a guessed delay lands mid-run.
      cy.on('layoutstop', () => {
        const target = cy.nodes('.focus-node')
        if (target.length > 0) cy.center(target)
      })
    },
    [onNodeClick, onNodeDoubleClick, onCyReady],
  )

  // Re-run layout when layout changes
  useEffect(() => {
    if (cyRef.current && nodes.length > 0) {
      cyRef.current.layout(layout).run()
    }
  }, [layout, nodes.length])


  if (nodes.length === 0) return null

  const elements = toCytoscapeElements(nodes, edges, focusFqn)

  return (
    <CytoscapeComponent
      key={instanceKey}
      elements={elements}
      stylesheet={graphStyles}
      layout={layout}
      cy={handleCyReady}
      className="h-full w-full"
      minZoom={0.2}
      maxZoom={3}
      wheelSensitivity={0.3}
    />
  )
}
