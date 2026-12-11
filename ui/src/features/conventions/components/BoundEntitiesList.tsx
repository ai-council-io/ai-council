import { useNavigate, useParams } from 'react-router'
import { Button } from '@/components/ui/button'
import { ExternalLink } from 'lucide-react'
import { Badge } from '@/components/ui/badge'

interface BoundEntity {
  fqn: string
  name: string
  node_type: string
}

export function BoundEntitiesList({ entities }: { entities: BoundEntity[] }) {
  const navigate = useNavigate()
  const { id: projectId } = useParams<{ id: string }>()

  if (!entities.length) return null

  return (
    <div className="space-y-1 mt-2">
      {entities.map((e) => (
        <div
          key={e.fqn}
          className="flex items-center justify-between rounded px-2 py-1 text-sm bg-muted/50"
        >
          <div className="flex items-center gap-2 min-w-0">
            <Badge variant="outline" className="text-xs shrink-0">
              {e.node_type}
            </Badge>
            <span className="truncate">{e.name || e.fqn}</span>
          </div>
          <Button
            variant="ghost"
            size="sm"
            className="h-6 w-6 p-0 shrink-0"
            onClick={() => navigate(`/projects/${projectId}/code?entity=${encodeURIComponent(e.fqn)}`)}
          >
            <ExternalLink className="h-3 w-3" />
          </Button>
        </div>
      ))}
    </div>
  )
}
