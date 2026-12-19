import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Maximize, LayoutGrid, X } from 'lucide-react'
import type { LayoutName } from '../lib/graph-layouts'
import { FAMILY_COLORS, FAMILY_LEGEND } from '../lib/graph-styles'

interface GraphToolbarProps {
  layout: LayoutName
  level: string
  depth: number
  /** Display name of the entity the view is centred on; null = whole project. */
  focusLabel: string | null
  nodeCount: number
  edgeCount: number
  onLayoutChange: (layout: LayoutName) => void
  onLevelChange: (level: string) => void
  onDepthChange: (depth: number) => void
  onClearFocus: () => void
  onFitToScreen: () => void
}

const layouts: { value: LayoutName; label: string }[] = [
  { value: 'force', label: 'Force' },
  { value: 'hierarchical', label: 'Tree' },
  { value: 'circle', label: 'Circle' },
]

/** Mirrors the backend's LEVEL_TO_EDGES (graph_service/domain/graph_view.py):
 *  the toolbar used to offer three of the four levels the API can answer. */
const levels = [
  { value: 'package', label: 'Package' },
  { value: 'module', label: 'Module' },
  { value: 'class', label: 'Class' },
  { value: 'function', label: 'Function' },
]

/** How many hops out from the focused entity. Beyond three the picture stops
 *  being a neighbourhood and starts being the whole project again. */
const DEPTHS = [1, 2, 3]

export function GraphToolbar({
  layout,
  level,
  depth,
  focusLabel,
  nodeCount,
  edgeCount,
  onLayoutChange,
  onLevelChange,
  onDepthChange,
  onClearFocus,
  onFitToScreen,
}: GraphToolbarProps) {
  const focused = focusLabel !== null

  return (
    // Both halves wrap: on a phone the counts and Fit take a line of their own below the
    // selectors instead of running past the right edge.
    <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 border-b bg-background px-4 py-2">
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
        {focused && (
          <Badge variant="outline" className="gap-1 text-[10px]" data-testid="focus-badge">
            <span className="max-w-[16rem] truncate">Focus: {focusLabel}</span>
            <button
              type="button"
              className="hover:text-foreground"
              onClick={onClearFocus}
              aria-label="Clear focus"
            >
              <X className="h-3 w-3" />
            </button>
          </Badge>
        )}

        <div className="flex flex-wrap items-center gap-1">
          <span className="mr-1 text-xs text-muted-foreground">Level:</span>
          {levels.map((l) => (
            <Button
              key={l.value}
              variant={level === l.value ? 'default' : 'outline'}
              size="sm"
              className="h-7 px-2.5 text-xs"
              aria-pressed={level === l.value}
              onClick={() => onLevelChange(l.value)}
            >
              {l.label}
            </Button>
          ))}
        </div>

        {/* Depth only means something around a focused entity */}
        {focused && (
          <div className="flex items-center gap-1" data-testid="depth-selector">
            <span className="mr-1 text-xs text-muted-foreground">Depth:</span>
            {DEPTHS.map((d) => (
              <Button
                key={d}
                variant={depth === d ? 'default' : 'outline'}
                size="sm"
                className="h-7 w-7 p-0 text-xs"
                onClick={() => onDepthChange(d)}
                aria-label={`Depth ${d}`}
              >
                {d}
              </Button>
            ))}
          </div>
        )}

        {/* Layout selector */}
        <div className="flex items-center gap-1">
          <LayoutGrid className="mr-1 h-3.5 w-3.5 text-muted-foreground" />
          {layouts.map((l) => (
            <Button
              key={l.value}
              variant={layout === l.value ? 'default' : 'outline'}
              size="sm"
              className="h-7 px-2.5 text-xs"
              onClick={() => onLayoutChange(l.value)}
            >
              {l.label}
            </Button>
          ))}
        </div>
      </div>

      <div className="flex shrink-0 items-center gap-3">
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          <Badge variant="secondary" className="text-[10px]">
            {nodeCount} nodes
          </Badge>
          <Badge variant="secondary" className="text-[10px]">
            {edgeCount} edges
          </Badge>
        </div>

        <div className="hidden items-center gap-2 border-l pl-3 xl:flex" data-testid="node-legend">
          {FAMILY_LEGEND.map((entry) => (
            <div key={entry.family} className="flex items-center gap-1">
              <div
                className="h-2.5 w-2.5 rounded-full"
                style={{ backgroundColor: FAMILY_COLORS[entry.family] }}
              />
              <span className="text-[10px] text-muted-foreground">{entry.label}</span>
            </div>
          ))}
        </div>

        <Button variant="outline" size="sm" className="h-7" onClick={onFitToScreen}>
          <Maximize className="mr-1 h-3 w-3" />
          <span className="text-xs">Fit</span>
        </Button>
      </div>
    </div>
  )
}
