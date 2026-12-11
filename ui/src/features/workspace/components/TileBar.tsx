import { useEffect, useMemo } from 'react'
import { Link, useLocation, useNavigate } from 'react-router'
import { GripVertical, X } from 'lucide-react'
import {
  DndContext,
  closestCenter,
  PointerSensor,
  useSensor,
  useSensors,
  type DragEndEvent,
} from '@dnd-kit/core'
import {
  SortableContext,
  horizontalListSortingStrategy,
  useSortable,
} from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import { useWorkspaceStore } from '@/stores/workspace-store'
import { useTasks } from '../api/use-tasks'
import { useProjects } from '@/features/dashboard/api/use-projects'
import { ACTIVE_STATUSES, TERMINAL_STATUSES } from '../lib/status-sets'
import type { Task } from '@/types/api'
import { cn } from '@/lib/utils'
import { reorderOnDragEnd } from '../lib/tile-reorder'
import { projectLabel as projectLabelOf } from '../lib/task-display-label'


// --------------------------------------------------------------------------- #
// TileBar — horizontal tab strip for /workspace (T5.3, P5, ADR-025).          #
//                                                                             #
// Renders one tile per id in workspace-store.openTaskIds. Each tile:          #
//   • drag grip (dnd-kit sortable, horizontal list strategy)                  #
//   • the task's name, or its project and branch                              #
//   • background-processing pulse dot for active-family statuses              #
//   • close × button (fades in on hover)                                      #
// The open task's tab is raised onto the page background, like a browser    #
// tab. No tabs → the component renders null (no empty strip). Shown from    #
// the md breakpoint up: a phone has no room for a second row of tabs.       #
// --------------------------------------------------------------------------- #



// --------------------------------------------------------------------------- #
// One tile. Used both inside SortableContext (drag-enabled) and as the        #
// DOM node the grip listener attaches to. Close × is event-boundaried so     #
// the parent <Link> doesn't fire a navigation.                                 #
// --------------------------------------------------------------------------- #


interface TileData {
  id: string
  projectLabel: string
  branch: string
  /** Trimmed user-editable task name, or null when unnamed. When set,
   *  the tile renders just the name (truncated); otherwise it falls
   *  back to ``project · branch``. */
  name: string | null
  /** Tooltip text — always carries enough to disambiguate. */
  tooltip: string
  isProcessing: boolean
  isActive: boolean
}


function Tile({
  tile,
  onClose,
}: {
  tile: TileData
  onClose: (e: React.MouseEvent) => void
}) {
  const {
    attributes,
    listeners,
    setNodeRef,
    transform,
    transition,
    isDragging,
  } = useSortable({ id: tile.id })

  const style: React.CSSProperties = {
    transform: CSS.Transform.toString(transform),
    transition,
    opacity: isDragging ? 0.5 : 1,
  }

  return (
    <div
      ref={setNodeRef}
      style={style}
      data-testid={`tile-${tile.id}`}
      data-active={tile.isActive ? 'true' : 'false'}
      className={cn(
        'group relative flex shrink-0 items-stretch rounded-t-md border border-b-0 transition-colors',
        tile.isActive
          ? 'border-border bg-background text-foreground'
          : 'border-transparent text-muted-foreground hover:bg-background/60 hover:text-foreground',
      )}
    >
      {/* Drag grip — only this surface receives pointer-down for drag.
          Keeps the tile's <Link> clickable for normal navigation. */}
      <button
        type="button"
        aria-label="Drag to reorder"
        {...attributes}
        {...listeners}
        className={cn(
          'flex items-center pl-1.5 pr-0.5',
          'text-muted-foreground/40 hover:text-muted-foreground',
          'cursor-grab active:cursor-grabbing',
          'touch-none', // dnd-kit recommends touch-none on handles
        )}
      >
        <GripVertical className="h-3 w-3" />
      </button>

      {/* Identifier link — becomes the navigation surface. */}
      <Link
        to={`/workspace/tasks/${encodeURIComponent(tile.id)}`}
        title={tile.tooltip}
        className="flex min-w-0 items-center gap-2 py-1.5 pl-1 pr-8 text-sm"
      >
        {/* Processing dot — only when relevant. `data-processing` is the
            probe the tests use to assert visibility. */}
        {tile.isProcessing ? (
          <span
            aria-hidden="true"
            data-processing="true"
            className="relative flex h-2 w-2 shrink-0"
          >
            <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-amber-400 opacity-75" />
            <span className="relative inline-flex h-2 w-2 rounded-full bg-amber-500" />
          </span>
        ) : null}
        {tile.name ? (
          <span className="max-w-[14rem] truncate">{tile.name}</span>
        ) : (
          <span className="flex max-w-[16rem] min-w-0 items-baseline gap-1">
            <span className="shrink-0 text-muted-foreground">{tile.projectLabel}</span>
            <code className="min-w-0 truncate font-mono text-xs">{tile.branch}</code>
          </span>
        )}
      </Link>

      {/* Close — absolute so it overlays the right padding of the link
          without breaking the baseline. Hidden until hover or tile is
          active (active tabs deserve a visible X so keyboard users can
          still see the control exists). */}
      <button
        type="button"
        aria-label="Close tab"
        data-testid={`tile-close-${tile.id}`}
        onClick={onClose}
        onPointerDown={(e) => e.stopPropagation()} // don't start a drag
        className={cn(
          'absolute right-1 top-1/2 -translate-y-1/2',
          'flex h-5 w-5 items-center justify-center rounded-sm',
          'text-muted-foreground hover:bg-muted hover:text-foreground',
          tile.isActive
            ? 'opacity-100'
            : 'opacity-0 group-hover:opacity-100 focus:opacity-100',
          'transition-opacity',
        )}
      >
        <X className="h-3 w-3" />
      </button>
    </div>
  )
}


// --------------------------------------------------------------------------- #
// Bar — coordinates the DnD context + lookups from useTasks / useProjects.    #
// --------------------------------------------------------------------------- #


export function TileBar() {
  const openTaskIds = useWorkspaceStore((s) => s.openTaskIds)
  const closeTaskTab = useWorkspaceStore((s) => s.closeTaskTab)

  const location = useLocation()
  const navigate = useNavigate()

  // Parse the active task id off the pathname directly, rather than
  // relying on useParams() — the TileBar lives in WorkspaceLayout, which
  // is ONE level above the :id route; useParams here wouldn't see `id`
  // in React Router v7's param scoping rules.
  const activeTaskId = useMemo(() => {
    const match = location.pathname.match(/^\/workspace\/tasks\/([^/]+)/)
    return match ? decodeURIComponent(match[1]!) : undefined
  }, [location.pathname])

  const tasksQuery = useTasks()
  const projectsQuery = useProjects()

  // Lookup maps — O(openTaskIds.length) per render, cheap at the scale
  // of a browser tab bar.
  const { taskById, projectNameById } = useMemo(() => {
    const t = new Map<string, Task>()
    for (const task of tasksQuery.data?.tasks ?? []) t.set(task.id, task)
    const p = new Map<string, string>()
    for (const proj of projectsQuery.data?.projects ?? []) p.set(proj.id, proj.name)
    return { taskById: t, projectNameById: p }
  }, [tasksQuery.data, projectsQuery.data])

  const tiles: TileData[] = useMemo(() => {
    return openTaskIds.map((id) => {
      const task = taskById.get(id)
      // An id that did not resolve is not a name: `projectLabel` says why
      // instead (outside this company, or still loading). No task yet —
      // the short id stands in as the branch label below.
      const projectLabel = task
        ? projectLabelOf(task.project_id, projectNameById, projectsQuery.isPending)
        : ''
      const branch = task?.branch ?? id.slice(0, 8)
      const trimmedName = task?.name?.trim() ?? ''
      const name = trimmedName.length > 0 ? trimmedName : null
      const shortId = id.slice(0, 8)
      const tooltip = name
        ? `${name} — ${projectLabel} · ${branch} · ${shortId}`
        : `${projectLabel} · ${branch} · ${shortId}`
      const isProcessing = task ? ACTIVE_STATUSES.has(task.status) : false
      const isActive = activeTaskId === id
      return { id, projectLabel, branch, name, tooltip, isProcessing, isActive }
    })
  }, [openTaskIds, taskById, projectNameById, projectsQuery.isPending, activeTaskId])

  // Auto-prune stale tiles. Two cases this catches:
  //
  //   1. Hard-deleted task — the row is gone from state-service so
  //      the tile would render as a stripped id-slice forever (the
  //      ``188ef9c2 / e3497ed6 / 30f04d16`` ghosts the user kept seeing
  //      after deleting tasks via DB cleanup or another browser tab).
  //   2. Terminal-status task — abandoned / archived / deleted. Once
  //      the workflow is done the tile is just clutter; no operator
  //      ever wants a permanently dead tab pinned at the top.
  //
  // Gates:
  //   • ``tasksQuery.isSuccess`` — never prune during initial load,
  //     when ``taskById`` is empty for legitimate "still fetching"
  //     reasons. Pruning then would clear every tile on a fresh page
  //     load.
  //   • ``id !== activeTaskId`` — never yank the open page out from
  //     under the user. They can stay on an abandoned task if they
  //     want to read the diff; the tile cleans itself up the moment
  //     they navigate to anything else.
  useEffect(() => {
    if (!tasksQuery.isSuccess) return
    for (const id of openTaskIds) {
      if (id === activeTaskId) continue
      const task = taskById.get(id)
      if (!task || TERMINAL_STATUSES.has(task.status)) {
        closeTaskTab(id)
      }
    }
  }, [tasksQuery.isSuccess, openTaskIds, taskById, activeTaskId, closeTaskTab])

  // Pointer sensor with a small activation distance so a normal click on
  // the grip doesn't start a drag accidentally — only > 4px movement
  // initiates the drag gesture.
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 4 } }))

  if (openTaskIds.length === 0) return null

  function handleClose(id: string) {
    return (e: React.MouseEvent) => {
      e.preventDefault()
      e.stopPropagation()
      const wasActive = location.pathname === `/workspace/tasks/${id}`
      closeTaskTab(id)
      if (wasActive) navigate('/workspace', { replace: true })
    }
  }

  function handleDragEnd(event: DragEndEvent) {
    const { active, over } = event
    if (!over || active.id === over.id) return
    reorderOnDragEnd(String(active.id), String(over.id))
  }

  return (
    <div data-testid="workspace-tile-bar" className="hidden border-b bg-muted/40 md:block">
      <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={handleDragEnd}>
        <SortableContext items={openTaskIds} strategy={horizontalListSortingStrategy}>
          <nav
            aria-label="Open workspace tasks"
            className="-mb-px flex items-end gap-0.5 overflow-x-auto px-2 pt-1.5 [scrollbar-width:thin]"
          >
            {tiles.map((tile) => (
              <Tile key={tile.id} tile={tile} onClose={handleClose(tile.id)} />
            ))}
          </nav>
        </SortableContext>
      </DndContext>
    </div>
  )
}


export default TileBar
