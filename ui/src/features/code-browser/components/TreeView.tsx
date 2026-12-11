import { useMemo } from 'react'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { EmptyState } from '@/components/common/EmptyState'
import { useProjectStats } from '@/features/explorer'
import { Code2 } from 'lucide-react'
import { useTreeLevel, useTreePath } from '../api/use-project-tree'
import { revealFromPath } from '../lib/tree-reveal'
import { TreeLevel } from './TreeNodeItem'

interface TreeViewProps {
  projectId: string | undefined
  selectedFqn: string | null
  onSelect: (fqn: string) => void
}

const formatCount = (n: number | undefined) => (n ?? 0).toLocaleString('en-US')

/**
 * The Code tree (ADR-161). Levels are read as they are opened, never the whole tree at once, so the
 * project's size in the strip comes from its stats rather than from counting what is loaded. The
 * path to the selected entity is asked for separately and opens the levels on its way.
 */
export function TreeView({ projectId, selectedFqn, onSelect }: TreeViewProps) {
  const roots = useTreeLevel(projectId, '')
  const { data: stats } = useProjectStats(projectId)
  const { data: path } = useTreePath(projectId, selectedFqn)
  const reveal = useMemo(() => revealFromPath(path), [path])

  if (!projectId || roots.isPending) {
    return (
      <div className="flex items-center justify-center py-12">
        <LoadingSpinner size={24} />
      </div>
    )
  }

  if (roots.isSuccess && (roots.data.pages[0]?.total ?? 0) === 0) {
    return (
      <EmptyState
        icon={<Code2 className="h-8 w-8" />}
        title="No code entities"
        description="Run an analysis to browse packages, modules, classes, and functions."
        projectId={projectId}
        compact
      />
    )
  }

  const byType = stats?.nodes_by_type
  return (
    <div className="flex h-full flex-col">
      <div className="border-b px-3 py-2 text-xs text-muted-foreground tabular-nums">
        {byType
          ? `${formatCount(byType.File)} files, ${formatCount(byType.Class)} classes, ${formatCount(byType.Function)} functions`
          : ' '}
      </div>
      {/* A plain scroll box, not Radix ScrollArea: its viewport lays its content out as a table,
          so one deep, long row widened EVERY row past the panel and pushed the counts out of
          sight (measured in Chrome on Keycloak: rows 675 px wide in a 320 px panel). */}
      <div data-tree-scroll className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden py-1">
        <TreeLevel
          projectId={projectId}
          parentFqn=""
          depth={0}
          selectedFqn={selectedFqn}
          onSelect={onSelect}
          reveal={reveal}
        />
      </div>
    </div>
  )
}
