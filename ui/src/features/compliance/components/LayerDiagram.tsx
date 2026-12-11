import { useNavigate } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { ExplainPanel } from '@/components/common/ExplainPanel'
import { denull } from '@/lib/utils'
import type { ArchGroupItem, LayerViolation } from '@/types/api'
import { AlertTriangle } from 'lucide-react'

interface LayerDiagramProps {
  groups: ArchGroupItem[]
  violations: LayerViolation[]
  projectId: string
}

const LAYER_COLORS = [
  'bg-blue-50 border-blue-200 dark:bg-blue-900/20 dark:border-blue-800',
  'bg-purple-50 border-purple-200 dark:bg-purple-900/20 dark:border-purple-800',
  'bg-green-50 border-green-200 dark:bg-green-900/20 dark:border-green-800',
  'bg-amber-50 border-amber-200 dark:bg-amber-900/20 dark:border-amber-800',
  'bg-cyan-50 border-cyan-200 dark:bg-cyan-900/20 dark:border-cyan-800',
  'bg-rose-50 border-rose-200 dark:bg-rose-900/20 dark:border-rose-800',
]

export function LayerDiagram({
  groups,
  violations,
  projectId,
}: LayerDiagramProps) {
  const navigate = useNavigate()

  // Build violation lookup: which groups have violations
  const violationsByGroup = new Map<string, LayerViolation[]>()
  for (const v of violations) {
    const existing = violationsByGroup.get(v.source_group) ?? []
    existing.push(v)
    violationsByGroup.set(v.source_group, existing)
  }

  if (groups.length === 0) {
    return (
      <div className="flex items-center justify-center h-48 text-muted-foreground">
        No architecture layers detected
      </div>
    )
  }

  return (
    <div className="space-y-2">
      {groups.map((group, i) => {
        const colorClass = LAYER_COLORS[i % LAYER_COLORS.length]
        const groupViolations = violationsByGroup.get(group.name) ?? []

        return (
          <div
            key={group.fqn}
            className={`border rounded-lg p-4 ${colorClass} transition-colors`}
          >
            <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
              <div className="flex min-w-0 flex-wrap items-center gap-2">
                {group.layer_order != null && (
                  <span className="shrink-0 text-xs font-mono bg-background/50 px-1.5 py-0.5 rounded">
                    L{group.layer_order}
                  </span>
                )}
                <h4 className="min-w-0 font-medium text-sm wrap-anywhere">{group.name}</h4>
                {denull(group.group_type) && (
                  <Badge variant="outline" className="shrink-0 text-xs">
                    {group.group_type}
                  </Badge>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {denull(group.architecture_style) && (
                  <Badge variant="secondary" className="shrink-0 text-xs">
                    {group.architecture_style}
                  </Badge>
                )}
                {groupViolations.length > 0 && (
                  <Badge variant="destructive" className="shrink-0 text-xs gap-1">
                    <AlertTriangle className="h-3 w-3" />
                    {groupViolations.length} violation(s)
                  </Badge>
                )}
              </div>
            </div>

            {group.members.length > 0 && (
              <div className="flex flex-wrap gap-1.5 mt-2">
                {group.members.map((member) => {
                  const shortName = member.split('.').pop() ?? member
                  return (
                    <button
                      key={member}
                      className="text-xs bg-background/60 hover:bg-background/90 px-2 py-1 rounded border transition-colors wrap-anywhere"
                      title={member}
                      onClick={() =>
                        navigate(
                          `/projects/${projectId}/code?fqn=${encodeURIComponent(member)}`,
                        )
                      }
                    >
                      {shortName}
                    </button>
                  )
                })}
              </div>
            )}

            {groupViolations.length > 0 && (
              <div className="mt-3 space-y-1">
                {groupViolations.map((v, vi) => (
                  <div key={vi}>
                    <div className="flex items-center gap-2 text-xs text-red-700 dark:text-red-400">
                      <AlertTriangle className="h-3 w-3 flex-shrink-0" />
                      <span className="min-w-0 wrap-anywhere">
                        {v.source_group} &rarr; {v.target_group}
                        {v.source_layer != null &&
                          v.target_layer != null &&
                          ` (L${v.source_layer} → L${v.target_layer})`}
                      </span>
                    </div>
                    <ExplainPanel
                      projectId={projectId}
                      question={`${v.source_group} ${v.target_group} layer dependency`}
                    />
                  </div>
                ))}
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}
