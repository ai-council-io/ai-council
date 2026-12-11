import { Link } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Separator } from '@/components/ui/separator'
import { Code2, Crosshair, X } from 'lucide-react'
import type { GraphNode, GraphEdge } from '@/types/api'
import { nodeColor } from '../lib/graph-styles'
import { shortFqn } from '../lib/fqn-labels'

interface NodeDetailPanelProps {
  node: GraphNode | null
  edges: GraphEdge[]
  projectId: string | undefined
  /** Already the centre of this view — offer the neighbours instead. */
  isFocused: boolean
  onFocus: (fqn: string) => void
  onClose: () => void
}

/** A neighbour is a way to keep going, not a string to read. */
function NeighbourRow({
  fqn,
  edgeType,
  onFocus,
}: {
  fqn: string
  edgeType: string
  onFocus: (fqn: string) => void
}) {
  return (
    <button
      type="button"
      className="flex w-full items-center gap-1 rounded px-1 py-0.5 text-left text-xs transition-colors hover:bg-muted/60"
      onClick={() => onFocus(fqn)}
      title={`Centre the graph on ${fqn}`}
    >
      <Badge variant="outline" className="px-1 py-0 text-[9px]">
        {edgeType}
      </Badge>
      {/* The stored FQN leads with the project id and the type prefix, which in
          a 320px column is forty characters of noise before the first one that
          identifies anything. The full string stays in the tooltip. */}
      <code className="truncate font-mono text-[11px]">{shortFqn(fqn)}</code>
    </button>
  )
}

export function NodeDetailPanel({
  node,
  edges,
  projectId,
  isFocused,
  onFocus,
  onClose,
}: NodeDetailPanelProps) {
  if (!node) return null

  const incoming = edges.filter((e) => e.target === node.id)
  const outgoing = edges.filter((e) => e.source === node.id)
  const color = nodeColor(node.node_type)

  // Filter out internal keys
  const displayProps = Object.entries(node.properties).filter(
    ([k]) =>
      !['id', 'fqn', 'label', 'node_type', 'nodeColor', 'source', 'target', 'edge_type', 'weight'].includes(k),
  )

  return (
    // data-testid: the e2e overflow probe has to prove this panel is ON SCREEN before it
    // measures anything — a probe run against a page where it never opened is green for
    // the wrong reason. Matching on `.w-80` would break the day the width changes.
    <div data-testid="node-detail-panel" className="flex h-full w-80 flex-col border-l bg-background">
      <div className="flex items-center justify-between p-4 pb-2">
        <h3 className="mr-2 flex-1 truncate text-sm font-semibold">{node.label}</h3>
        <Button variant="ghost" size="icon" className="h-7 w-7 shrink-0" onClick={onClose}>
          <X className="h-4 w-4" />
        </Button>
      </div>

      <Separator />

      <ScrollArea className="flex-1 p-4">
        <div className="space-y-4">
          <div className="flex flex-wrap gap-2">
            {projectId && (
              <Link
                to={`/projects/${projectId}/code?fqn=${encodeURIComponent(node.fqn)}`}
                className="inline-flex items-center gap-1.5 rounded border px-2.5 py-1.5 text-xs transition-colors hover:bg-muted/50"
              >
                <Code2 className="h-3.5 w-3.5" />
                View in code
              </Link>
            )}
            {!isFocused && (
              <button
                type="button"
                className="inline-flex items-center gap-1.5 rounded border px-2.5 py-1.5 text-xs transition-colors hover:bg-muted/50"
                onClick={() => onFocus(node.fqn)}
              >
                <Crosshair className="h-3.5 w-3.5" />
                Focus here
              </button>
            )}
          </div>

          {/* FQN */}
          <div>
            <p className="text-xs text-muted-foreground">FQN</p>
            <code className="mt-1 block break-all font-mono text-xs">{node.fqn}</code>
          </div>

          {/* Type badge */}
          <div>
            <p className="text-xs text-muted-foreground">Type</p>
            <Badge className="mt-1 text-[10px]" style={{ backgroundColor: color }}>
              {node.node_type}
            </Badge>
          </div>

          {/* Properties */}
          {displayProps.length > 0 && (
            <div>
              <p className="mb-2 text-xs text-muted-foreground">Properties</p>
              <div className="space-y-1">
                {displayProps.map(([key, val]) => (
                  <div key={key} className="flex justify-between text-xs">
                    <span className="text-muted-foreground">{key}</span>
                    <span className="font-mono">{String(val)}</span>
                  </div>
                ))}
              </div>
            </div>
          )}

          <Separator />

          {/* Incoming */}
          <div>
            <p className="mb-1 text-xs text-muted-foreground">Incoming ({incoming.length})</p>
            {incoming.length === 0 ? (
              <p className="text-xs text-muted-foreground/50">Nothing depends on this.</p>
            ) : (
              <div className="space-y-0.5">
                {incoming.map((e, i) => (
                  <NeighbourRow key={i} fqn={e.source} edgeType={e.edge_type} onFocus={onFocus} />
                ))}
              </div>
            )}
          </div>

          {/* Outgoing */}
          <div>
            <p className="mb-1 text-xs text-muted-foreground">Outgoing ({outgoing.length})</p>
            {outgoing.length === 0 ? (
              <p className="text-xs text-muted-foreground/50">This depends on nothing here.</p>
            ) : (
              <div className="space-y-0.5">
                {outgoing.map((e, i) => (
                  <NeighbourRow key={i} fqn={e.target} edgeType={e.edge_type} onFocus={onFocus} />
                ))}
              </div>
            )}
          </div>
        </div>
      </ScrollArea>
    </div>
  )
}
