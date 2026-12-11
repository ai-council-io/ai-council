import { useParams } from 'react-router'
import { useNavigate } from 'react-router'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { useArchitecture } from '../api/use-architecture'
import { LayerDiagram } from './LayerDiagram'
import { Puzzle } from 'lucide-react'
import { denull } from '@/lib/utils'
import { EmptyState } from '@/components/common/EmptyState'
import type { DetectedPatternItem } from '@/types/api'
import { Layers } from 'lucide-react'

function PatternCard({
  pattern,
  projectId,
}: {
  pattern: DetectedPatternItem
  projectId: string
}) {
  const navigate = useNavigate()
  return (
    <Card>
      <CardContent className="p-4 space-y-2">
        <div className="flex items-center justify-between">
          <span className="font-medium text-sm capitalize">
            {pattern.pattern_type.replace(/_/g, ' ')}
          </span>
          <Badge variant="outline" className="text-xs">
            {pattern.level}
          </Badge>
        </div>

        <div className="flex items-center gap-2">
          <div className="flex-1 h-1.5 bg-muted rounded-full overflow-hidden">
            <div
              className={`h-full rounded-full ${
                pattern.confidence >= 0.7
                  ? 'bg-green-500'
                  : pattern.confidence >= 0.4
                    ? 'bg-yellow-500'
                    : 'bg-red-500'
              }`}
              style={{ width: `${pattern.confidence * 100}%` }}
            />
          </div>
          <span className="text-xs text-muted-foreground tabular-nums">
            {(pattern.confidence * 100).toFixed(0)}%
          </span>
        </div>

        {pattern.participants.length > 0 && (
          <div className="flex flex-wrap gap-1 mt-1">
            {pattern.participants.map((p, i) => (
              <ParticipantButton
                key={i}
                participant={p}
                onOpen={(fqn) =>
                  navigate(`/projects/${projectId}/code?fqn=${encodeURIComponent(fqn)}`)
                }
              />
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  )
}

/** One participant of a detected pattern; its role wraps to a line of its own, whole. */
function ParticipantButton({
  participant,
  onOpen,
}: {
  participant: DetectedPatternItem['participants'][number]
  onOpen: (fqn: string) => void
}) {
  const fqn = (participant.fqn as string) ?? ''
  const name = (participant.name as string) ?? fqn.split('.').pop() ?? ''
  const role = (participant.role as string) ?? ''
  return (
    <button
      className="text-xs bg-muted hover:bg-muted/80 px-1.5 py-0.5 rounded transition-colors wrap-anywhere"
      title={`${fqn}${role ? ` (${role})` : ''}`}
      onClick={() => fqn && onOpen(fqn)}
    >
      {name}
      {role && (
        <>
          <wbr />
          <span className="text-muted-foreground ml-1">({role})</span>
        </>
      )}
    </button>
  )
}

export function ArchitectureTab() {
  const { id: projectId } = useParams<{ id: string }>()
  const { data, isLoading, error } = useArchitecture(projectId)

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-64">
        <LoadingSpinner />
      </div>
    )
  }

  if (error || !data) {
    return (
      <div className="p-6 text-destructive">
        Failed to load architecture data
      </div>
    )
  }

  const isEmpty =
    data.groups.length === 0 && data.patterns.length === 0

  // Group patterns by type
  const patternsByType = new Map<string, DetectedPatternItem[]>()
  for (const p of data.patterns) {
    const existing = patternsByType.get(p.pattern_type) ?? []
    existing.push(p)
    patternsByType.set(p.pattern_type, existing)
  }

  return (
    <div className="space-y-6">
      {denull(data.architecture_style) && (
        <div className="flex items-center gap-2">
          <Badge variant="secondary">{data.architecture_style}</Badge>
        </div>
      )}

      {isEmpty && (
        <EmptyState
          icon={<Layers className="h-10 w-10" />}
          title="No architecture data"
          description="Run a full analysis (L1-L9) to detect layers, patterns, and violations."
          projectId={projectId}
          compact
        />
      )}

      {/* Layer Diagram */}
      {data.groups.length > 0 && (
        <Card>
          <CardHeader className="pb-3">
            <div className="flex items-center justify-between">
              <CardTitle className="text-base">Layers</CardTitle>
              <div className="flex gap-2">
                <Badge variant="outline" className="text-xs">
                  {data.groups.length} group(s)
                </Badge>
                {data.violations.length > 0 && (
                  <Badge variant="destructive" className="text-xs">
                    {data.violations.length} violation(s)
                  </Badge>
                )}
              </div>
            </div>
          </CardHeader>
          <CardContent>
            <LayerDiagram
              groups={data.groups}
              violations={data.violations}
              projectId={projectId!}
            />
          </CardContent>
        </Card>
      )}

      {/* Patterns */}
      {data.patterns.length > 0 && (
        <Card>
          <CardHeader className="pb-3">
            <div className="flex items-center gap-2">
              <Puzzle className="h-4 w-4" />
              <CardTitle className="text-base">Detected Patterns</CardTitle>
              <Badge variant="outline" className="text-xs ml-auto">
                {data.patterns.length} pattern(s)
              </Badge>
            </div>
          </CardHeader>
          <CardContent>
            {Array.from(patternsByType.entries()).map(([type, patterns]) => (
              <div key={type} className="mb-4 last:mb-0">
                <h4 className="text-sm font-medium mb-2 capitalize">
                  {type.replace(/_/g, ' ')}
                </h4>
                <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                  {patterns.map((p, i) => (
                    <PatternCard
                      key={`${p.fqn}-${i}`}
                      pattern={p}
                      projectId={projectId!}
                    />
                  ))}
                </div>
              </div>
            ))}
          </CardContent>
        </Card>
      )}
    </div>
  )
}
