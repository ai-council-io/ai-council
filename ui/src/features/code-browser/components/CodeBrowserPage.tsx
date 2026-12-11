import { useEffect, useState } from 'react'
import { useParams, useSearchParams } from 'react-router'
import { Button } from '@/components/ui/button'
import { Separator } from '@/components/ui/separator'
import { apiClient } from '@/lib/api-client'
import { TreeView } from './TreeView'
import { EntityDetailPanel } from './EntityDetailPanel'
import { CodeSearchPanel } from './CodeSearchPanel'
import { ArrowLeft, FolderTree, Search } from 'lucide-react'
import { cn } from '@/lib/utils'

type LeftTab = 'tree' | 'search'

export default function CodeBrowserPage() {
  const { id } = useParams<{ id: string }>()
  const [searchParams, setSearchParams] = useSearchParams()
  const selectedFqn = searchParams.get('fqn')
  const [leftTab, setLeftTab] = useState<LeftTab>('tree')

  const handleSelect = (fqn: string) => {
    setSearchParams({ fqn }, { replace: true })
  }

  const handleSearchNavigate = async (filePath: string, line: number) => {
    if (!id) return
    // Resolve to the enclosing Class/Function at this line; module-level lines
    // resolve to null, so fall back to opening the file node itself.
    const fileFqn = `${id}::file/${filePath}`
    try {
      const resp = await apiClient.get<{ fqn: string | null }>(
        `/projects/${id}/resolve-location`,
        { params: { file_path: filePath, line } },
      )
      handleSelect(resp.data.fqn || fileFqn)
    } catch {
      handleSelect(fileFqn)
    }
    setLeftTab('tree')
  }

  // Deep link from a finding (e.g. SonarQube): `?file_path=…&line=…` opens the
  // referenced location, then collapses back to a clean `?fqn=…` URL.
  const deepLinkFilePath = searchParams.get('file_path')
  const deepLinkLine = searchParams.get('line')
  useEffect(() => {
    if (deepLinkFilePath) {
      void handleSearchNavigate(deepLinkFilePath, Number(deepLinkLine) || 0)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [deepLinkFilePath, deepLinkLine])

  return (
    // On a phone one panel at a time: the tree until an entity is chosen, then the entity across
    // the whole width with a way back. Side by side, the card was left about 55 px beside the
    // 320 px tree (measured 2026-10-21). The address is the same either way (`?fqn=`).
    <div className="absolute inset-0 flex">
      {/* Left panel: Tree or Search */}
      <div
        className={cn(
          'w-full shrink-0 flex-col md:flex md:w-80 md:border-r',
          selectedFqn ? 'hidden' : 'flex',
        )}
      >
        {/* Tab switcher */}
        <div className="flex border-b">
          <button
            type="button"
            className={cn(
              'flex-1 flex items-center justify-center gap-1.5 px-3 py-2 text-xs font-medium transition-colors',
              leftTab === 'tree'
                ? 'border-b-2 border-primary text-foreground'
                : 'text-muted-foreground hover:text-foreground',
            )}
            onClick={() => setLeftTab('tree')}
          >
            <FolderTree className="h-3.5 w-3.5" />
            Tree
          </button>
          <button
            type="button"
            className={cn(
              'flex-1 flex items-center justify-center gap-1.5 px-3 py-2 text-xs font-medium transition-colors',
              leftTab === 'search'
                ? 'border-b-2 border-primary text-foreground'
                : 'text-muted-foreground hover:text-foreground',
            )}
            onClick={() => setLeftTab('search')}
          >
            <Search className="h-3.5 w-3.5" />
            Search
          </button>
        </div>

        {/* Tab content */}
        <div className="flex-1 min-h-0">
          {leftTab === 'tree' ? (
            <TreeView projectId={id} selectedFqn={selectedFqn} onSelect={handleSelect} />
          ) : (
            <CodeSearchPanel projectId={id} onNavigate={handleSearchNavigate} />
          )}
        </div>
      </div>

      <Separator orientation="vertical" className="hidden md:block" />

      {/* Detail panel */}
      <div className={cn('min-w-0 flex-1 flex-col md:flex', selectedFqn ? 'flex' : 'hidden')}>
        <div className="flex shrink-0 items-center border-b px-2 py-1 md:hidden">
          <Button
            variant="ghost"
            size="sm"
            aria-label="Back to the tree"
            onClick={() => setSearchParams({}, { replace: true })}
          >
            <ArrowLeft className="h-4 w-4" />
            Tree
          </Button>
        </div>
        <div className="min-h-0 flex-1">
          {id && (
            <EntityDetailPanel
              projectId={id}
              fqn={selectedFqn}
              onNavigate={handleSelect}
            />
          )}
        </div>
      </div>
    </div>
  )
}
