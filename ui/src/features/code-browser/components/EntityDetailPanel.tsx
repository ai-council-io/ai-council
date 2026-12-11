import { useState } from 'react'
import { useNavigate } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { CallCoverageNotice } from '@/components/common/CallCoverageNotice'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { ExplainPanel } from '@/components/common/ExplainPanel'
import { useEntityContext } from '../api/use-entity-context'
import { useFindUsages } from '../api/use-find-usages'
import { EntityBreadcrumb } from './EntityBreadcrumb'
import { SourceSection } from './SourceSection'
import { denull } from '@/lib/utils'
import { graphHref } from '@/features/explorer/lib/graph-link'
import type { EntityDependency } from '@/types/api'
import {
  ArrowDownLeft,
  ArrowUpRight,
  Code2,
  Network,
  Layers,
  AlertTriangle,
  Puzzle,
  FileCode,
  Search,
} from 'lucide-react'

interface EntityDetailPanelProps {
  projectId: string
  fqn: string | null
  onNavigate: (fqn: string) => void
}

const TYPE_COLORS: Record<string, string> = {
  Repository: 'bg-orange-500/10 text-orange-700 dark:text-orange-400',
  PythonPackage: 'bg-amber-500/10 text-amber-700 dark:text-amber-400',
  PythonModule: 'bg-blue-500/10 text-blue-700 dark:text-blue-400',
  Class: 'bg-purple-500/10 text-purple-700 dark:text-purple-400',
  Function: 'bg-green-500/10 text-green-700 dark:text-green-400',
}

const EDGE_TYPE_LABELS: Record<string, string> = {
  DEPENDS_ON: 'Depends on',
  IMPORTS: 'Imports',
  CALLS: 'Calls',
  INHERITS: 'Inherits',
  CONTAINS: 'Contains',
  DETECTED_IN: 'Detected in',
}

/** What a listed row needs — the shape dependencies and usages share. */
type ListedEdge = Pick<EntityDependency, 'fqn' | 'name' | 'edge_type' | 'file_path' | 'start_line' | 'candidates'>

function DepGroupedList({
  deps,
  onNavigate,
}: {
  deps: ListedEdge[]
  onNavigate: (fqn: string) => void
}) {
  const groups = new Map<string, ListedEdge[]>()
  for (const dep of deps) {
    const group = groups.get(dep.edge_type) ?? []
    group.push(dep)
    groups.set(dep.edge_type, group)
  }

  return (
    <div className="space-y-3">
      {[...groups.entries()].map(([edgeType, items]) => (
        <div key={edgeType}>
          <div className="text-[10px] font-medium text-muted-foreground uppercase tracking-wider mb-1">
            {EDGE_TYPE_LABELS[edgeType] ?? edgeType.replace(/_/g, ' ')} ({items.length})
          </div>
          <div className="space-y-0.5">
            {items.map((dep, i) => (
              <button
                key={`${dep.fqn}-${i}`}
                type="button"
                className="flex w-full items-center gap-2 rounded px-2 py-1.5 text-sm hover:bg-accent/50 transition-colors text-left group"
                onClick={() => onNavigate(dep.fqn)}
                title={dep.fqn}
              >
                <span className="font-mono text-xs truncate flex-1 group-hover:text-foreground">
                  {dep.name}
                </span>
                {dep.candidates != null && dep.candidates > 1 && (
                  <Badge
                    variant="outline"
                    data-testid="usage-candidates"
                    className="text-[10px] px-1 py-0 shrink-0 text-muted-foreground"
                    title={`The language left ${dep.candidates} declarations this call may reach; the analysis drew an edge to each, so this one may not be the target.`}
                  >
                    1 of {dep.candidates} candidates
                  </Badge>
                )}
                {dep.file_path && (
                  <span className="text-[10px] text-muted-foreground shrink-0 tabular-nums">
                    {dep.file_path.split('/').pop()}
                    {dep.start_line != null && `:${dep.start_line}`}
                  </span>
                )}
              </button>
            ))}
          </div>
        </div>
      ))}
    </div>
  )
}

function UsagesSection({
  projectId,
  fqn,
  onNavigate,
}: {
  projectId: string
  fqn: string
  onNavigate: (fqn: string) => void
}) {
  const [open, setOpen] = useState(false)
  const { data, isLoading } = useFindUsages(open ? projectId : undefined, open ? fqn : null)

  return (
    <div>
      <button
        type="button"
        className="inline-flex items-center gap-1.5 text-xs px-2.5 py-1.5 rounded border hover:bg-muted/50 transition-colors"
        onClick={() => setOpen(!open)}
      >
        <Search className="h-3.5 w-3.5" />
        Find Usages
        {data && (
          <Badge variant="secondary" className="text-[10px] px-1 py-0 ml-1">
            {data.total}
          </Badge>
        )}
      </button>

      {open && (
        <div className="mt-2 space-y-2">
          {/* "No usages found" is not "unused" where the target's language has no call edges. */}
          <CallCoverageNotice coverage={data?.call_coverage} variant="inline" />
          {isLoading && (
            <div className="flex items-center gap-2 py-2 text-xs text-muted-foreground">
              <LoadingSpinner size={14} />
              Loading usages...
            </div>
          )}
          {data && data.usages.length === 0 && (
            <p className="text-xs text-muted-foreground py-2">No usages found</p>
          )}
          {data && data.usages.length > 0 && (
            <Card>
              <CardContent className="p-2">
                <DepGroupedList deps={data.usages} onNavigate={onNavigate} />
              </CardContent>
            </Card>
          )}
        </div>
      )}
    </div>
  )
}

export function EntityDetailPanel({ projectId, fqn, onNavigate }: EntityDetailPanelProps) {
  const navigate = useNavigate()
  const { data: context, isLoading } = useEntityContext(projectId, fqn)

  if (!fqn) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
        Select an entity from the tree to view details
      </div>
    )
  }

  if (isLoading) {
    return (
      <div className="flex h-full items-center justify-center">
        <LoadingSpinner size={24} />
      </div>
    )
  }

  if (!context?.entity) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
        Entity not found
      </div>
    )
  }

  const entity = context.entity
  const typeColor = TYPE_COLORS[entity.node_type] ?? 'bg-muted text-muted-foreground'

  const props = entity.properties
  const metrics = [
    { label: 'LOC', value: props.loc },
    { label: 'Complexity', value: props.cyclomatic_complexity },
    { label: 'Cognitive', value: props.cognitive_complexity },
    { label: 'Coupling', value: props.coupling },
    { label: 'Params', value: props.params_count },
    { label: 'Depth', value: props.inheritance_depth },
  ].filter((m) => denull(m.value) != null && m.value !== 0)


  return (
    // A plain box, not a Radix ScrollArea: that viewport is display:table and grows to its widest
    // child, which pushed the right-aligned file path and candidate mark of every listed row past
    // the visible edge in a narrow window. Vertical scroll only; long lines wrap or truncate.
    <div data-detail-scroll className="h-full overflow-y-auto overflow-x-hidden">
      <div className="space-y-4 p-4">
        {/* Breadcrumb */}
        {context.breadcrumb.length > 0 && (
          <EntityBreadcrumb items={context.breadcrumb} onNavigate={onNavigate} />
        )}

        {/* Header */}
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <h2 className="text-lg font-semibold">{entity.name}</h2>
            <Badge className={typeColor}>{entity.node_type}</Badge>
            {context.arch_group && (
              <Badge variant="outline" className="text-xs">
                {context.arch_group}
              </Badge>
            )}
          </div>
          <p className="font-mono text-xs text-muted-foreground break-all">{entity.fqn}</p>
          {entity.file_path && (
            <p className="flex items-center gap-1 text-xs text-muted-foreground">
              <FileCode className="h-3 w-3 shrink-0" />
              <span className="min-w-0 break-all">
                {entity.file_path}
                {entity.start_line != null && `:${entity.start_line}`}
              </span>
            </p>
          )}
        </div>

        {/* Metrics */}
        {metrics.length > 0 && (
          <div className="grid grid-cols-3 gap-2">
            {metrics.map((m) => (
              <Card key={m.label} className="p-0">
                <CardContent className="px-3 py-2">
                  <div className="text-xs text-muted-foreground">{m.label}</div>
                  <div className="text-lg font-semibold">{String(m.value)}</div>
                </CardContent>
              </Card>
            ))}
          </div>
        )}

        <SourceSection context={context} entity={entity} />

        {/* Children (methods/nested) */}
        {context.children.length > 0 && (
          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="flex items-center gap-2 text-sm">
                <Code2 className="h-4 w-4" />
                Children ({context.children.length})
              </CardTitle>
            </CardHeader>
            <CardContent>
              <div className="space-y-0.5">
                {context.children.map((child) => (
                  <button
                    key={child.fqn}
                    type="button"
                    className="flex w-full items-center justify-between rounded px-2 py-1.5 text-sm hover:bg-accent/50 transition-colors text-left"
                    onClick={() => onNavigate(child.fqn)}
                  >
                    <span className="font-mono text-xs truncate flex-1">{child.name}</span>
                    <div className="flex items-center gap-2 text-xs text-muted-foreground ml-2 shrink-0">
                      <Badge variant="outline" className="text-[10px] px-1 py-0">
                        {child.node_type}
                      </Badge>
                      {child.start_line != null && (
                        <span className="tabular-nums">L{child.start_line}</span>
                      )}
                    </div>
                  </button>
                ))}
              </div>
            </CardContent>
          </Card>
        )}

        {/* Dependents (incoming) */}
        {context.dependents.length > 0 && (
          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="flex items-center gap-2 text-sm">
                <ArrowDownLeft className="h-4 w-4" />
                Dependents ({context.dependents.length})
              </CardTitle>
            </CardHeader>
            <CardContent>
              <DepGroupedList deps={context.dependents} onNavigate={onNavigate} />
            </CardContent>
          </Card>
        )}

        {/* Dependencies (outgoing) */}
        {context.dependencies.length > 0 && (
          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="flex items-center gap-2 text-sm">
                <ArrowUpRight className="h-4 w-4" />
                Dependencies ({context.dependencies.length})
              </CardTitle>
            </CardHeader>
            <CardContent>
              <DepGroupedList deps={context.dependencies} onNavigate={onNavigate} />
            </CardContent>
          </Card>
        )}

        {/* Smells */}
        {context.smells.length > 0 && (
          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="flex items-center gap-2 text-sm">
                <AlertTriangle className="h-4 w-4 text-amber-500" />
                Smells ({context.smells.length})
              </CardTitle>
            </CardHeader>
            <CardContent>
              <div className="space-y-1.5">
                {context.smells.map((smell, i) => (
                  <div key={i} className="flex items-start gap-2 text-sm">
                    <Badge
                      variant="outline"
                      className={`text-[10px] shrink-0 ${
                        smell.severity === 'critical' || smell.severity === 'high'
                          ? 'border-red-300 text-red-700 dark:text-red-400'
                          : smell.severity === 'medium'
                            ? 'border-yellow-300 text-yellow-700 dark:text-yellow-400'
                            : 'border-muted-foreground/30'
                      }`}
                    >
                      {smell.severity}
                    </Badge>
                    <div>
                      <span className="font-medium text-xs">{denull(smell.smell_type) ?? 'Unknown'}</span>
                      {denull(smell.description) && (
                        <p className="text-xs text-muted-foreground mt-0.5">{smell.description}</p>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </CardContent>
          </Card>
        )}

        {/* Patterns */}
        {context.patterns.length > 0 && (
          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="flex items-center gap-2 text-sm">
                <Puzzle className="h-4 w-4" />
                Patterns ({context.patterns.length})
              </CardTitle>
            </CardHeader>
            <CardContent>
              <div className="space-y-1.5">
                {context.patterns.map((pattern, i) => (
                  <div key={i} className="flex items-center gap-2 text-sm">
                    <span className="font-medium text-xs capitalize">
                      {pattern.pattern_type.replace(/_/g, ' ')}
                    </span>
                    {pattern.role && (
                      <Badge variant="outline" className="text-[10px]">
                        {pattern.role}
                      </Badge>
                    )}
                    <span className="text-xs text-muted-foreground ml-auto tabular-nums">
                      {(pattern.confidence * 100).toFixed(0)}%
                    </span>
                  </div>
                ))}
              </div>
            </CardContent>
          </Card>
        )}

        {/* Cross-links + Find Usages */}
        {fqn && (
          <div className="space-y-2">
            <div className="flex flex-wrap gap-2">
              <button
                className="flex items-center gap-1.5 text-xs px-2.5 py-1.5 rounded border hover:bg-muted/50 transition-colors"
                onClick={() => navigate(graphHref(projectId, fqn, entity.node_type))}
              >
                <Network className="h-3.5 w-3.5" />
                View in graph
              </button>
              <button
                className="flex items-center gap-1.5 text-xs px-2.5 py-1.5 rounded border hover:bg-muted/50 transition-colors"
                onClick={() => navigate(`/projects/${projectId}/compliance`)}
              >
                <Layers className="h-3.5 w-3.5" />
                Architecture Layer
              </button>
            </div>

            <UsagesSection projectId={projectId} fqn={fqn} onNavigate={onNavigate} />

            {/* LLM Explain */}
            <ExplainPanel
              projectId={projectId}
              question={`${entity.name} ${fqn}`}
            />
          </div>
        )}

        {/* Empty state */}
        {context.dependents.length === 0 &&
          context.dependencies.length === 0 &&
          context.children.length === 0 &&
          metrics.length === 0 && (
            <div className="py-4 text-center text-sm text-muted-foreground">
              No metrics or dependencies available for this entity.
            </div>
          )}
      </div>
    </div>
  )
}
