import { Link, useParams } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { Code2 } from 'lucide-react'
import { ExplainPanel } from '@/components/common/ExplainPanel'
import { severityBadgeClass } from '../lib/source-display'
import type { ArchSmellItem } from '@/types/api'

interface SmellsListProps {
  smells: ArchSmellItem[]
  projectId: string
}

export function SmellsList({ smells, projectId }: SmellsListProps) {
  const { id: routeProjectId } = useParams<{ id: string }>()
  const resolvedProjectId = projectId || routeProjectId || ''

  if (smells.length === 0) {
    return (
      <div className="py-8 text-center text-sm text-muted-foreground">
        No smells in this category.
      </div>
    )
  }

  return (
    <div className="space-y-2">
      {smells.map((smell, i) => (
        <div
          key={`${smell.type}-${i}`}
          className="rounded-lg border p-3 space-y-2"
        >
          <div className="flex items-center gap-2">
            <Badge className={severityBadgeClass(smell.severity)}>
              {smell.severity}
            </Badge>
            {smell.description && (
              <span className="text-sm text-muted-foreground">{smell.description}</span>
            )}
          </div>
          {smell.affected_entities.length > 0 && (
            <div className="flex flex-col gap-0.5">
              {smell.affected_entities.map((entity) => (
                <Link
                  key={entity.fqn}
                  to={`/projects/${projectId}/code?fqn=${encodeURIComponent(entity.fqn)}`}
                  className="inline-flex items-center gap-1.5 text-xs text-primary hover:underline rounded px-1.5 py-1 transition-colors text-left group w-fit"
                >
                  <Code2 className="h-3 w-3 shrink-0" />
                  <span className="font-mono">{entity.name}</span>
                </Link>
              ))}
            </div>
          )}
          {resolvedProjectId && (
            <ExplainPanel
              projectId={resolvedProjectId}
              question={`${smell.type.replace(/_/g, ' ')} ${smell.affected_entities
                .map((e) => e.fqn)
                .join(' ')}`}
            />
          )}
        </div>
      ))}
    </div>
  )
}
