import { useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import { FolderOpen } from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from '@/components/ui/dialog'
import { useWorkspaceStore } from '@/stores/workspace-store'
import { useTasks } from '../api/use-tasks'
import { useProjects } from '@/features/dashboard/api/use-projects'
import type { Task } from '@/types/api'
import { cn } from '@/lib/utils'


// --------------------------------------------------------------------------- #
// QuickOpenPalette — Cmd+P jump-to-open-tab (T5.5, P5, ADR-025).             #
//                                                                             #
// Deliberate narrow scope: only the tabs already in workspace-store. Users   #
// reach for Cmd+P when they know the tab exists and just need to land on it. #
// For "find any task / action" they use Cmd+K (CommandPalette).              #
//                                                                             #
// Visual distinction: EMERALD accent vs CommandPalette's amber — so the two  #
// surfaces are instantly distinguishable by tint alone.                       #
// --------------------------------------------------------------------------- #


interface QuickOpenRow {
  id: string
  projectLabel: string
  branch: string
  shortId: string
}


interface QuickOpenPaletteProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}


export function QuickOpenPalette({ open, onOpenChange }: QuickOpenPaletteProps) {
  const [input, setInput] = useState('')
  const [selectedIndex, setSelectedIndex] = useState(0)
  const inputRef = useRef<HTMLInputElement | null>(null)

  const navigate = useNavigate()
  const openTaskIds = useWorkspaceStore((s) => s.openTaskIds)
  const tasksQuery = useTasks()
  const projectsQuery = useProjects()

  // Reset on close — render-time previous-value sentinel, not useEffect, to
  // avoid a transient paint with stale state between dialog close and reset.
  const [openSnapshot, setOpenSnapshot] = useState(open)
  if (openSnapshot !== open) {
    setOpenSnapshot(open)
    if (!open) {
      setInput('')
      setSelectedIndex(0)
    }
  }

  function handleInputChange(e: React.ChangeEvent<HTMLInputElement>) {
    setInput(e.target.value)
    setSelectedIndex(0)
  }

  // Build lookup maps for O(N) row construction.
  const { taskById, projectNameById } = useMemo(() => {
    const t = new Map<string, Task>()
    for (const task of tasksQuery.data?.tasks ?? []) t.set(task.id, task)
    const p = new Map<string, string>()
    for (const proj of projectsQuery.data?.projects ?? []) p.set(proj.id, proj.name)
    return { taskById: t, projectNameById: p }
  }, [tasksQuery.data, projectsQuery.data])

  // Preserve openTaskIds order — that's the user's navigation history.
  const allRows: QuickOpenRow[] = useMemo(() => {
    return openTaskIds.map((id) => {
      const task = taskById.get(id)
      const projectLabel = task
        ? projectNameById.get(task.project_id) ?? task.project_id.slice(0, 6)
        : ''
      // Fallback to short-id when the task metadata hasn't loaded yet.
      // Keeps the list stable across refetches.
      const branch = task?.branch ?? id.slice(0, 8)
      return { id, projectLabel, branch, shortId: id.slice(0, 8) }
    })
  }, [openTaskIds, taskById, projectNameById])

  // Substring filter (case-insensitive) on branch + project name.
  const rows: QuickOpenRow[] = useMemo(() => {
    const q = input.trim().toLowerCase()
    if (q === '') return allRows
    return allRows.filter(
      (r) =>
        r.branch.toLowerCase().includes(q) ||
        r.projectLabel.toLowerCase().includes(q) ||
        r.id.toLowerCase().includes(q),
    )
  }, [allRows, input])

  // Clamp selection when the filter narrows rows out from under it.
  // Computed on render so it's also the source of truth for highlighting.
  const effectiveIndex = selectedIndex >= rows.length ? 0 : selectedIndex

  function activate(row: QuickOpenRow) {
    navigate(`/workspace/tasks/${encodeURIComponent(row.id)}`)
    onOpenChange(false)
  }

  function handleKeyDown(e: React.KeyboardEvent<HTMLInputElement>) {
    if (rows.length === 0) return
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setSelectedIndex((effectiveIndex + 1) % rows.length)
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setSelectedIndex((effectiveIndex - 1 + rows.length) % rows.length)
    } else if (e.key === 'Enter') {
      e.preventDefault()
      const row = rows[effectiveIndex] ?? rows[0]
      if (!row) return
      activate(row)
    }
  }

  const hasOpenTabs = openTaskIds.length > 0

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className={cn(
          // Narrower than Cmd+K (max-w-xl → max-w-md) and a hair lower
          // on the viewport (top-[20vh] vs top-[15vh]) so both palettes
          // can coexist visually on the same pixel real estate without
          // overlap if someone Cmd+K then Cmd+P'd in rapid succession.
          'top-[20vh] translate-y-0',
          'max-w-md gap-0 overflow-hidden p-0',
          'bg-background',
        )}
      >
        {/* Required by Radix a11y contract; hidden visually. */}
        <DialogTitle className="sr-only">Quick open</DialogTitle>
        <DialogDescription className="sr-only">
          Type to filter your currently-open task tabs and press Enter to jump.
        </DialogDescription>

        {/* Input row */}
        <div className="flex items-center gap-2 border-b px-4 py-3">
          <FolderOpen aria-hidden="true" className="h-4 w-4 shrink-0 text-muted-foreground" />
          <input
            ref={inputRef}
            value={input}
            onChange={handleInputChange}
            onKeyDown={handleKeyDown}
            placeholder={
              hasOpenTabs
                ? 'Jump to an open tab…'
                : 'Nothing to jump to'
            }
            aria-label="Jump to an open tab"
            autoFocus
            disabled={!hasOpenTabs}
            className={cn(
              'min-w-0 flex-1 bg-transparent outline-none',
              // 16px on a phone: iOS zooms the page into any field typed below it.
              'text-base text-foreground sm:text-sm',
              'placeholder:text-muted-foreground',
              'disabled:cursor-not-allowed',
            )}
          />
          <kbd
            data-testid="quickopen-mode-chip"
            className="hidden shrink-0 rounded border bg-muted px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground sm:inline-block"
          >
            ⌘P
          </kbd>
        </div>

        {/* Body */}
        <div
          className="max-h-[50dvh] overflow-y-auto p-1"
          role="listbox"
          aria-label="Open tabs"
        >
          {!hasOpenTabs ? (
            // The "no tabs" empty state — nudges toward Cmd+K for discovery.
            <div className="space-y-1 px-4 py-8 text-center">
              <p className="text-sm font-medium">No open tabs</p>
              <p className="text-sm text-muted-foreground">
                Press <kbd className="mx-0.5 rounded border bg-muted px-1.5 py-0.5 font-mono text-xs text-foreground">⌘K</kbd> to find a task.
              </p>
            </div>
          ) : rows.length === 0 ? (
            <div className="space-y-1 px-4 py-8 text-center">
              <p className="text-sm font-medium">No matches</p>
              <p className="text-sm text-muted-foreground">Try a shorter query.</p>
            </div>
          ) : (
            rows.map((row, idx) => {
              const isSelected = idx === effectiveIndex
              return (
                <button
                  key={row.id}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  data-branch={row.branch}
                  data-selected={isSelected}
                  onClick={() => activate(row)}
                  onMouseEnter={() => setSelectedIndex(idx)}
                  className={cn(
                    'flex w-full min-w-0 items-center gap-3 rounded-md px-3 py-2 text-left text-sm transition-colors',
                    isSelected ? 'bg-muted' : 'hover:bg-muted/50',
                  )}
                >
                  <code className="w-16 shrink-0 truncate font-mono text-[11px] text-muted-foreground">
                    {row.shortId}
                  </code>
                  <span className="flex min-w-0 flex-1 items-baseline gap-1.5">
                    {row.projectLabel ? (
                      <>
                        <span className="truncate text-muted-foreground">
                          {row.projectLabel}
                        </span>
                        <span aria-hidden="true" className="text-muted-foreground/40">·</span>
                      </>
                    ) : null}
                    <code className="min-w-0 truncate font-mono text-xs text-foreground">
                      {row.branch}
                    </code>
                  </span>
                </button>
              )
            })
          )}
        </div>

        {/* Footer — "Jump" names this palette's one action, apart from Cmd+K's "Open". */}
        <div className="flex items-center gap-3 border-t bg-muted/30 px-4 py-2 text-xs text-muted-foreground">
          <span>↑↓ Navigate</span>
          <span>↵ Jump</span>
          <span>Esc Close</span>
        </div>
      </DialogContent>
    </Dialog>
  )
}


export default QuickOpenPalette
