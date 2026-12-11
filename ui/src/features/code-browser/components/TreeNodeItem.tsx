import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Box, Braces, ChevronRight, FileCode2, FileText, Folder, FolderGit2, FolderOpen, FunctionSquare, Loader2, Package,
} from 'lucide-react'
import { cn } from '@/lib/utils'
import { extractApiError } from '@/lib/api-errors'
import type { TreeNode } from '@/types/api'
import { useTreeLevel } from '../api/use-project-tree'
import type { TreeReveal } from '../lib/tree-reveal'

const NODE_ICONS: Record<string, React.ReactNode> = {
  Repository: <FolderGit2 className="h-4 w-4 text-orange-500" />,
  Directory: <FolderOpen className="h-4 w-4 text-yellow-600" />,
  File: <FileText className="h-4 w-4 text-muted-foreground" />,
  PythonPackage: <Folder className="h-4 w-4 text-amber-500" />,
  PythonModule: <FileCode2 className="h-4 w-4 text-blue-500" />,
  PHPNamespace: <Folder className="h-4 w-4 text-indigo-500" />,
  PHPFile: <FileCode2 className="h-4 w-4 text-indigo-400" />,
  TSPackage: <Package className="h-4 w-4 text-sky-500" />,
  TSModule: <FileCode2 className="h-4 w-4 text-sky-400" />,
  GoModule: <Package className="h-4 w-4 text-cyan-500" />,
  GoPackage: <Folder className="h-4 w-4 text-cyan-400" />,
  Class: <Box className="h-4 w-4 text-purple-500" />,
  Function: <FunctionSquare className="h-4 w-4 text-green-500" />,
  Method: <Braces className="h-4 w-4 text-teal-500" />,
}

interface TreeLevelProps {
  projectId: string
  parentFqn: string
  depth: number
  selectedFqn: string | null
  onSelect: (fqn: string) => void
  reveal: TreeReveal
}

const rowIndent = (depth: number) => ({ paddingLeft: `${depth * 16 + 8 + 20}px` })
const formatCount = (n: number) => n.toLocaleString('en-US')

/**
 * One level of the Code tree, read a page at a time (ADR-161): its rows in the server's order, then
 * a row saying how many are not loaded yet. It loads further pages by itself only when the selected
 * entity stands past them.
 */
export function TreeLevel({ projectId, parentFqn, depth, selectedFqn, onSelect, reveal }: Readonly<TreeLevelProps>) {
  const level = useTreeLevel(projectId, parentFqn)
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = level
  const pages = level.data?.pages
  const nodes = useMemo(() => {
    // A graph re-analysed between two pages can repeat a node; draw it once.
    const seen = new Set<string>()
    return (pages ?? []).flatMap((page) => page.nodes).filter((n) => !seen.has(n.fqn) && !!seen.add(n.fqn))
  }, [pages])
  const total = pages?.[0]?.total ?? 0
  const needed = reveal.minRows.get(parentFqn) ?? 0

  useEffect(() => {
    if (nodes.length < needed && hasNextPage && !isFetchingNextPage) void fetchNextPage()
  }, [nodes.length, needed, hasNextPage, isFetchingNextPage, fetchNextPage])

  if (level.isPending) {
    return (
      <div className="flex items-center gap-1.5 py-1 text-xs text-muted-foreground" style={rowIndent(depth)}>
        <Loader2 className="h-3 w-3 animate-spin motion-reduce:animate-none" />
        Loading…
      </div>
    )
  }
  if (level.isError && nodes.length === 0) {
    return <FailedRow depth={depth} error={level.error} onRetry={() => void level.refetch()} />
  }
  return (
    <>
      {nodes.map((node) => (
        <TreeNodeItem
          key={node.fqn}
          projectId={projectId}
          node={node}
          depth={depth}
          selectedFqn={selectedFqn}
          onSelect={onSelect}
          reveal={reveal}
        />
      ))}
      {level.isFetchNextPageError ? (
        <FailedRow depth={depth} error={level.error} onRetry={() => void fetchNextPage()} />
      ) : hasNextPage && (
        <button
          type="button"
          disabled={isFetchingNextPage}
          className="flex w-full items-center rounded-sm py-1 pr-2 text-xs text-muted-foreground hover:bg-accent/50 hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:hover:bg-transparent"
          style={rowIndent(depth)}
          onClick={() => void fetchNextPage()}
        >
          {isFetchingNextPage ? 'Loading…' : `Show more (${formatCount(total - nodes.length)} left)`}
        </button>
      )}
    </>
  )
}

function FailedRow({ depth, error, onRetry }: Readonly<{ depth: number; error: unknown; onRetry: () => void }>) {
  return (
    <div className="flex items-start gap-2 py-1 pr-2 text-xs" style={rowIndent(depth)}>
      <span className="min-w-0 text-destructive">{extractApiError(error, 'This level did not load.')}</span>
      <button
        type="button"
        className="shrink-0 text-muted-foreground underline underline-offset-2 hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
        onClick={onRetry}
      >
        Retry
      </button>
    </div>
  )
}

interface TreeNodeItemProps {
  projectId: string
  node: TreeNode
  depth: number
  selectedFqn: string | null
  onSelect: (fqn: string) => void
  reveal: TreeReveal
}

export function TreeNodeItem({ projectId, node, depth, selectedFqn, onSelect, reveal }: Readonly<TreeNodeItemProps>) {
  const opens = node.child_count > 0
  // A folded row is also every directory it stands for: selecting one of them selects the row.
  const isSelected = selectedFqn === node.fqn || node.folded.some((dir) => dir.fqn === selectedFqn)
  const [expanded, setExpanded] = useState(depth < 1 || reveal.ancestors.has(node.fqn))
  const icon = NODE_ICONS[node.node_type] ?? <FileCode2 className="h-4 w-4 text-muted-foreground" />
  const buttonRef = useRef<HTMLButtonElement>(null)

  // A newly arrived path (a cross-link, a search hit, a deep link) opens the levels on its way.
  // Only on its arrival: a reader may still collapse a level the path went through.
  const [seenReveal, setSeenReveal] = useState(reveal)
  if (seenReveal !== reveal) {
    setSeenReveal(reveal)
    if (reveal.ancestors.has(node.fqn) && !expanded) setExpanded(true)
  }

  // Bring the selected node into view when it arrives — including when its page loads later.
  // Only when it is out of sight, and then to the middle, so a revealed entity arrives with its
  // neighbours around it while a click on a row already on screen does not move the tree.
  // Instantly, not smoothly: a smooth scroll never runs in a tab that is not visible (measured
  // 2026-09-24 in Chrome: 0 px smooth, 10 109 px instant), so a link opened in a background tab
  // left the entity 11 000 px below.
  useEffect(() => {
    const row = buttonRef.current
    if (!isSelected || !row) return
    const view = row.closest('[data-tree-scroll]')?.getBoundingClientRect()
    const box = row.getBoundingClientRect()
    if (!view || box.top < view.top || box.bottom > view.bottom) row.scrollIntoView({ block: 'center' })
  }, [isSelected])

  return (
    <div>
      <button
        ref={buttonRef}
        type="button"
        title={node.fqn}
        aria-current={isSelected ? 'true' : undefined}
        aria-expanded={opens ? expanded : undefined}
        className={cn(
          'flex w-full items-center gap-1.5 rounded-sm px-2 py-1 text-sm hover:bg-accent/50 transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring',
          isSelected && 'bg-accent text-accent-foreground',
        )}
        style={{ paddingLeft: `${depth * 16 + 8}px` }}
        onClick={() => {
          onSelect(node.fqn)
          if (opens) setExpanded((e) => !e)
        }}
      >
        {opens ? (
          <ChevronRight
            className={cn(
              'h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform',
              expanded && 'rotate-90',
            )}
          />
        ) : (
          <span className="w-3.5 shrink-0" />
        )}
        {/* The row is as wide as the panel, so on a deep level the name gives way — never the icon. */}
        <span className="flex shrink-0">{icon}</span>
        <span className="min-w-0 truncate">
          {node.folded.length > 0 && (
            <span className="text-muted-foreground">{node.folded.map((dir) => `${dir.name}/`).join('')}</span>
          )}
          {node.name}
        </span>
        {opens && (
          <span className="ml-auto shrink-0 pl-2 text-[11px] tabular-nums text-muted-foreground/70">
            {formatCount(node.child_count)}
          </span>
        )}
      </button>
      {expanded && opens && (
        <TreeLevel
          projectId={projectId}
          parentFqn={node.fqn}
          depth={depth + 1}
          selectedFqn={selectedFqn}
          onSelect={onSelect}
          reveal={reveal}
        />
      )}
    </div>
  )
}
