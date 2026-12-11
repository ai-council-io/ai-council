import { useCallback, useMemo, useRef, useState } from 'react'
import { useParams, useSearchParams } from 'react-router'
import { CallCoverageNotice } from '@/components/common/CallCoverageNotice'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { Button } from '@/components/ui/button'
import { useGraph } from '../api/use-graph'
import { GraphCanvas } from './GraphCanvas'
import { GraphToolbar } from './GraphToolbar'
import { NodeDetailPanel } from './NodeDetailPanel'
import { layoutPresets, type LayoutName } from '../lib/graph-layouts'
import type { GraphNode } from '@/types/api'
import type cytoscape from 'cytoscape'
import { Info, Network } from 'lucide-react'
import { EmptyState } from '@/components/common/EmptyState'
import { extractApiError } from '@/lib/api-errors'
import { labelFromFqn } from '../lib/fqn-labels'

const LEVEL_LABELS: Record<string, string> = {
  package: 'package',
  module: 'module',
  class: 'class',
  function: 'function',
}

const DEFAULT_LEVEL = 'package'
const DEFAULT_DEPTH = 2

/**
 * The graph around one entity.
 *
 * The question lives in the URL — `?start_fqn=…&level=…&depth=…` — for two
 * reasons. It is what "View in graph" already produces from the code browser's
 * entity panel, so that entry point costs nothing; and a focused view is then a
 * link: reloadable, bookmarkable, and openable twice side by side, which is the
 * whole point of a screen built for comparing.
 *
 * Without `start_fqn` the same page draws the whole project at the chosen
 * level, and clearing the focus is the way back out to it — whole to part and
 * back on one address. (It shared that address with a C4 page until ADR-114
 * removed it.)
 */
export default function ExplorerPage() {
  const { id: projectId } = useParams<{ id: string }>()
  const [searchParams, setSearchParams] = useSearchParams()
  const [layoutName, setLayoutName] = useState<LayoutName>('force')
  const [selectedNode, setSelectedNode] = useState<GraphNode | null>(null)
  const cyRef = useRef<cytoscape.Core | null>(null)

  const startFqn = searchParams.get('start_fqn')
  const level = searchParams.get('level') ?? DEFAULT_LEVEL
  const depth = Number(searchParams.get('depth')) || DEFAULT_DEPTH

  const { data, isLoading, error } = useGraph({ projectId, level, depth, startFqn })

  const setParams = useCallback(
    (changes: Record<string, string | null>, replace: boolean) => {
      const next = new URLSearchParams(searchParams)
      for (const [key, value] of Object.entries(changes)) {
        if (value === null) next.delete(key)
        else next.set(key, value)
      }
      setSearchParams(next, { replace })
    },
    [searchParams, setSearchParams],
  )

  // Level and depth reshape the same question — replace, so Back is not a
  // trail of toggles. Focus asks a NEW question, so it pushes and Back
  // returns to the entity the user came from.
  const handleLevelChange = useCallback(
    (next: string) => {
      setSelectedNode(null)
      setParams({ level: next }, true)
    },
    [setParams],
  )

  const handleDepthChange = useCallback(
    (next: number) => setParams({ depth: String(next) }, true),
    [setParams],
  )

  const handleFocus = useCallback(
    (fqn: string) => {
      setSelectedNode(null)
      setParams({ start_fqn: fqn }, false)
    },
    [setParams],
  )

  const handleClearFocus = useCallback(() => {
    setSelectedNode(null)
    // Depth only shapes a walk out of a centre, so leaving it on the address
    // would show the reader a parameter that does not affect what they see.
    // Level goes back to the package overview: the whole project drawn at class
    // level is thousands of nodes, not an overview.
    setParams({ start_fqn: null, depth: null, level: null }, false)
  }, [setParams])

  const handleFitToScreen = useCallback(() => {
    cyRef.current?.fit(undefined, 40)
  }, [])

  const handleCyReady = useCallback((cy: cytoscape.Core) => {
    cyRef.current = cy
  }, [])

  // What the SERVER resolved the request to. The URL carries whatever the
  // linking screen had — often a shortened FQN — while every node comes back
  // with the canonical, project-prefixed one, so comparing the two never
  // matches and the centre cannot be marked. graph-service names it instead.
  const resolvedFocus = data?.start_fqn || null

  const focusLabel = useMemo(() => {
    if (!startFqn) return null
    const onCanvas = data?.nodes.find((n) => n.fqn === (resolvedFocus ?? startFqn))
    return onCanvas?.label ?? labelFromFqn(resolvedFocus ?? startFqn)
  }, [startFqn, resolvedFocus, data])

  const levelLabel = LEVEL_LABELS[level] ?? level
  const nodes = data?.nodes ?? []
  const edges = data?.edges ?? []

  // Three different silences, and the product must not answer them the same
  // way. graph-service deliberately returns the start node on its own when the
  // neighbourhood is empty, precisely so "nothing depends on this" and "this
  // does not exist" stop looking alike (graph_view.py `_ego_graph`).
  const missing = !!startFqn && !isLoading && !error && nodes.length === 0
  const isolated = !!startFqn && nodes.length > 0 && edges.length === 0
  const emptyLevel = !startFqn && !isLoading && !error && nodes.length === 0

  // Says what happens, not what it undoes — and keeps one accessible name per
  // control, since the toolbar chip's ✕ is already "Clear focus".
  const showEverythingButton = (
    <Button size="sm" variant="outline" onClick={handleClearFocus}>
      Show the whole project
    </Button>
  )

  return (
    <div className="absolute inset-0 flex flex-col">
      <GraphToolbar
        layout={layoutName}
        level={level}
        depth={depth}
        focusLabel={focusLabel}
        nodeCount={nodes.length}
        edgeCount={edges.length}
        onLayoutChange={setLayoutName}
        onLevelChange={handleLevelChange}
        onDepthChange={handleDepthChange}
        onClearFocus={handleClearFocus}
        onFitToScreen={handleFitToScreen}
      />

      {isolated && (
        <div
          className="flex items-start gap-2 border-b bg-muted/40 px-4 py-2 text-xs text-muted-foreground"
          data-testid="isolated-notice"
        >
          <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <p>
            <span className="font-medium text-foreground">{focusLabel}</span> has no {levelLabel}
            -level connections within {depth} {depth === 1 ? 'hop' : 'hops'}. Try another level, a
            greater depth, or clear the focus to see the whole project.
          </p>
        </div>
      )}

      {/* What a missing call edge means for each language on screen: an empty neighbourhood of a
          function reads as "calls nothing" unless it says its language's calls are not built. */}
      <CallCoverageNotice coverage={data?.call_coverage} />

      <div className="flex flex-1 overflow-hidden">
        {isLoading ? (
          <div className="flex flex-1 items-center justify-center">
            <LoadingSpinner size={32} />
          </div>
        ) : error ? (
          <div className="flex flex-1 items-center justify-center p-6">
            <div className="rounded-lg border border-destructive/50 bg-destructive/10 p-6 text-center">
              <p className="text-sm text-destructive">
                Failed to load graph: {extractApiError(error, 'Unknown error')}
              </p>
            </div>
          </div>
        ) : missing ? (
          <div className="flex-1">
            <EmptyState
              icon={<Network className="h-10 w-10" />}
              title={`No entity matches ${focusLabel}`}
              description="It may have been renamed or removed since this link was made. Clear the focus to see the whole project, or re-run the analysis to refresh the graph."
              action={showEverythingButton}
              compact
            />
          </div>
        ) : emptyLevel ? (
          <div className="flex-1">
            <EmptyState
              icon={<Network className="h-10 w-10" />}
              title={`Nothing to draw at ${levelLabel} level`}
              description="Pick another level, or run an analysis to populate the graph."
              projectId={projectId}
              compact
            />
          </div>
        ) : (
          <>
            {/* min-w-0: a flex child defaults to min-width:auto, so the canvas
                refuses to shrink below its intrinsic width and pushes the
                fixed-width panel clean out of the row. Measured in Chrome:
                the panel sat at left=1916 in a 1916px window — open, correct,
                and invisible. */}
            <div className="min-w-0 flex-1">
              <GraphCanvas
                nodes={nodes}
                edges={edges}
                layout={layoutPresets[layoutName]}
                onNodeClick={setSelectedNode}
                onNodeDoubleClick={(node) => handleFocus(node.fqn)}
                focusFqn={resolvedFocus}
                onCyReady={handleCyReady}
                instanceKey={`${level}-${layoutName}-${depth}-${startFqn ?? 'all'}`}
              />
            </div>

            {selectedNode && (
              <NodeDetailPanel
                node={selectedNode}
                edges={edges}
                projectId={projectId}
                isFocused={selectedNode.fqn === resolvedFocus}
                onFocus={handleFocus}
                onClose={() => setSelectedNode(null)}
              />
            )}
          </>
        )}
      </div>
    </div>
  )
}
