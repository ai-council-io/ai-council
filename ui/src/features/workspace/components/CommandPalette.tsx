import { useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import {
  BookOpen,
  ChevronRight,
  FileCode2,
  Layers,
  ListTodo,
  ScrollText,
  Search,
} from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from '@/components/ui/dialog'
import { useTasks } from '../api/use-tasks'
import { useProjects } from '@/features/dashboard/api/use-projects'
import { ACTIVE_STATUSES } from '../lib/status-sets'
import { STATUS_VISUAL } from '../lib/status-visual'
import type { Task, TaskStatus } from '@/types/api'
import { cn } from '@/lib/utils'
import { parsePrefix, type PaletteMode } from '../lib/palette-input'


// --------------------------------------------------------------------------- #
// CommandPalette — Cmd+K launcher for /workspace (T5.4, P5, ADR-025).        #
//                                                                             #
// Prefix grammar (typed into the input):                                      #
//   t:<query>   → filter open + all tasks by project name / branch / id.     #
//   >[query]    → filter static workspace actions.                            #
//   f:[query]   → file search (stub — "coming in later iteration").          #
//   c:[query]   → conventions (stub).                                         #
//   k:[query]   → knowledge entries (stub).                                   #
//   <free text> → mixed mode: active tasks + top actions.                    #
// --------------------------------------------------------------------------- #


// --------------------------------------------------------------------------- #
// Prefix parser — pure, exported for unit tests.                               #
// --------------------------------------------------------------------------- #


// --------------------------------------------------------------------------- #
// Result row shape — unified interface across categories.                      #
// --------------------------------------------------------------------------- #


interface PaletteRow {
  key: string
  mode: PaletteMode
  icon: React.ReactNode
  label: React.ReactNode
  /** Small muted right-side text — status, shortcut hint, category label. */
  hint?: string
  /** Called on Enter / click. Returns true if the palette should close. */
  activate: () => boolean
}


// Static action list — kept small and hand-curated so Cmd+K stays fast
// to scan. Grow cautiously; the palette is a tool not a menu.
interface StaticAction {
  label: string
  matchTerms: string[]
  run: (nav: (to: string) => void) => void
}


const STATIC_ACTIONS: StaticAction[] = [
  {
    label: 'New task',
    matchTerms: ['new', 'task', 'create', 'start'],
    run: (nav) => nav('/workspace/new-task'),
  },
  {
    label: 'Go to workspace hub',
    matchTerms: ['hub', 'home', 'workspace', 'overview'],
    run: (nav) => nav('/workspace'),
  },
  {
    label: 'Back to project dashboard',
    matchTerms: ['dashboard', 'projects', 'back', 'exit'],
    run: (nav) => nav('/'),
  },
]


function actionsForQuery(query: string, nav: (to: string) => void): PaletteRow[] {
  const q = query.toLowerCase()
  return STATIC_ACTIONS
    .filter(
      (a) =>
        q === '' ||
        a.label.toLowerCase().includes(q) ||
        a.matchTerms.some((term) => term.includes(q) || q.includes(term)),
    )
    .map((a) => ({
      key: `action:${a.label}`,
      mode: 'actions' as const,
      icon: <ChevronRight className="h-3.5 w-3.5 text-foreground/60" />,
      label: a.label,
      hint: 'action',
      activate: () => {
        a.run(nav)
        return true
      },
    }))
}


function tasksForQuery(
  query: string,
  tasks: readonly Task[],
  projectName: Map<string, string>,
  nav: (to: string) => void,
): PaletteRow[] {
  const q = query.toLowerCase()
  return tasks
    .filter((t) => {
      if (q === '') return true
      const proj = projectName.get(t.project_id) ?? t.project_id
      return (
        t.branch.toLowerCase().includes(q) ||
        proj.toLowerCase().includes(q) ||
        t.id.toLowerCase().includes(q)
      )
    })
    .map((t) => {
      const proj = projectName.get(t.project_id) ?? t.project_id
      const isActive = ACTIVE_STATUSES.has(t.status)
      return {
        key: `task:${t.id}`,
        mode: 'tasks' as const,
        icon: (
          <ListTodo
            className={cn(
              'h-3.5 w-3.5',
              isActive
                ? 'text-amber-500 dark:text-amber-400'
                : 'text-foreground/60',
            )}
          />
        ),
        label: (
          <span className="flex items-baseline gap-1.5 min-w-0">
            <span className="truncate text-muted-foreground/80">{proj}</span>
            <span className="text-muted-foreground/40">·</span>
            <code className="min-w-0 truncate font-mono text-xs text-foreground">
              {t.branch}
            </code>
          </span>
        ),
        hint: statusHint(t.status),
        activate: () => {
          nav(`/workspace/tasks/${encodeURIComponent(t.id)}`)
          return true
        },
      } satisfies PaletteRow
    })
}


function statusHint(status: TaskStatus): string {
  // The same word the status badge uses everywhere else.
  return STATUS_VISUAL[status].label
}


function stubRow(mode: PaletteMode, label: string): PaletteRow {
  const iconByMode: Record<PaletteMode, React.ReactNode> = {
    tasks: <ListTodo className="h-3.5 w-3.5" />,
    actions: <ChevronRight className="h-3.5 w-3.5" />,
    files: <FileCode2 className="h-3.5 w-3.5" />,
    conventions: <ScrollText className="h-3.5 w-3.5" />,
    knowledge: <BookOpen className="h-3.5 w-3.5" />,
    mixed: <Layers className="h-3.5 w-3.5" />,
  }
  return {
    key: `stub:${mode}`,
    mode,
    icon: <span className="text-muted-foreground/50">{iconByMode[mode]}</span>,
    label: (
      <span className="text-muted-foreground italic">{label}</span>
    ),
    hint: 'soon',
    activate: () => false, // not activatable
  }
}


// --------------------------------------------------------------------------- #
// Main component                                                               #
// --------------------------------------------------------------------------- #


interface CommandPaletteProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}


const PLACEHOLDER_BY_MODE: Record<PaletteMode, string> = {
  tasks: 'Type to filter tasks…',
  actions: 'Type to filter actions…',
  files: 'Files — coming later',
  conventions: 'Conventions — coming later',
  knowledge: 'Knowledge — coming later',
  mixed: 'Type to search — t: tasks, > actions',
}


const MODE_CHIP_LABEL: Record<PaletteMode, string> = {
  tasks: 'Tasks',
  actions: 'Actions',
  files: 'Files — soon',
  conventions: 'Conventions — soon',
  knowledge: 'Knowledge — soon',
  mixed: 'Search all',
}


export function CommandPalette({ open, onOpenChange }: CommandPaletteProps) {
  const [input, setInput] = useState('')
  const [selectedIndex, setSelectedIndex] = useState(0)
  const inputRef = useRef<HTMLInputElement | null>(null)

  const navigate = useNavigate()
  const tasksQuery = useTasks()
  const projectsQuery = useProjects()

  // Reset on close so reopening starts clean. Done as a render-time
  // previous-value sentinel — running it in useEffect would force a second
  // paint with the post-close state still visible.
  const [openSnapshot, setOpenSnapshot] = useState(open)
  if (openSnapshot !== open) {
    setOpenSnapshot(open)
    if (!open) {
      setInput('')
      setSelectedIndex(0)
    }
  }

  // Typing resets selection to the top of the filtered set — matches
  // VS Code / Slack / Linear.
  function handleInputChange(e: React.ChangeEvent<HTMLInputElement>) {
    setInput(e.target.value)
    setSelectedIndex(0)
  }

  const parsed = useMemo(() => parsePrefix(input), [input])

  const projectName = useMemo(() => {
    const m = new Map<string, string>()
    for (const p of projectsQuery.data?.projects ?? []) m.set(p.id, p.name)
    return m
  }, [projectsQuery.data])

  const rows: PaletteRow[] = useMemo(() => {
    const tasks = tasksQuery.data?.tasks ?? []
    switch (parsed.mode) {
      case 'tasks':
        return tasksForQuery(parsed.query, tasks, projectName, navigate)
      case 'actions':
        return actionsForQuery(parsed.query, navigate)
      case 'files':
        return [stubRow('files', '— file search coming in a later iteration')]
      case 'conventions':
        return [stubRow('conventions', '— conventions search coming in a later iteration')]
      case 'knowledge':
        return [stubRow('knowledge', '— knowledge search coming in a later iteration')]
      case 'mixed': {
        // Mixed view: first, active tasks matching free text; then top-3 actions.
        const taskRows = tasksForQuery(parsed.query, tasks, projectName, navigate)
          .slice(0, 6)
        const actionRows = actionsForQuery(parsed.query, navigate).slice(0, 3)
        return [...taskRows, ...actionRows]
      }
    }
  }, [parsed.mode, parsed.query, tasksQuery.data, projectName, navigate])

  // Clamp the index when the rows shrink under the cursor (e.g. typing
  // narrows the list). Computed on render so we never read past the end —
  // the effective index doubles as the source of truth for highlighting and
  // for keyboard navigation.
  const effectiveIndex = selectedIndex >= rows.length ? 0 : selectedIndex

  // Keyboard navigation + Enter handling.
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
      const shouldClose = row.activate()
      if (shouldClose) onOpenChange(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className={cn(
          // Override radix-dialog's centered-by-default positioning —
          // command palettes belong near the top of the viewport.
          'top-[15vh] translate-y-0',
          'max-w-xl gap-0 p-0 overflow-hidden',
          // Mono-heavy surface so the prompt aesthetic reads.
          'bg-background',
        )}
      >
        {/* Radix requires a DialogTitle for a11y; we don't show it visually. */}
        <DialogTitle className="sr-only">Command palette</DialogTitle>
        <DialogDescription className="sr-only">
          Type a prefix and query to find tasks, actions, or trigger workspace
          commands.
        </DialogDescription>

        {/* Input row — the prompt, with the active mode on the right. */}
        <div className="flex items-center gap-2 border-b px-4 py-3">
          <Search aria-hidden="true" className="h-4 w-4 shrink-0 text-muted-foreground" />
          <input
            ref={inputRef}
            value={input}
            onChange={handleInputChange}
            onKeyDown={handleKeyDown}
            placeholder={PLACEHOLDER_BY_MODE[parsed.mode]}
            aria-label="Search tasks and actions"
            autoFocus
            className={cn(
              'min-w-0 flex-1 bg-transparent outline-none',
              // 16px on a phone: iOS zooms the page into any field typed below it.
              'text-base text-foreground sm:text-sm',
              'placeholder:text-muted-foreground',
            )}
          />
          <span
            data-testid="palette-mode-chip"
            className={cn(
              'shrink-0 rounded-md border px-1.5 py-0.5 text-xs',
              parsed.mode === 'mixed'
                ? 'text-muted-foreground'
                : 'bg-muted font-medium text-foreground',
            )}
          >
            {MODE_CHIP_LABEL[parsed.mode]}
          </span>
        </div>

        {/* Results list. */}
        <div
          className="max-h-[50dvh] overflow-y-auto p-1"
          role="listbox"
          aria-label="Palette results"
        >
          {rows.length === 0 ? (
            <div className="space-y-1 px-4 py-8 text-center">
              <p className="text-sm font-medium">No matches</p>
              <p className="text-sm text-muted-foreground">Try a different query.</p>
            </div>
          ) : (
            rows.map((row, idx) => {
              const isSelected = idx === effectiveIndex
              return (
                <button
                  key={row.key}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  data-selected={isSelected}
                  onClick={() => {
                    const shouldClose = row.activate()
                    if (shouldClose) onOpenChange(false)
                  }}
                  onMouseEnter={() => setSelectedIndex(idx)}
                  className={cn(
                    'flex w-full min-w-0 items-center gap-3 rounded-md px-3 py-2 text-left transition-colors',
                    isSelected ? 'bg-muted' : 'hover:bg-muted/50',
                  )}
                >
                  <span className="shrink-0">{row.icon}</span>
                  <span className="min-w-0 flex-1 text-sm">{row.label}</span>
                  {row.hint ? (
                    <span className="shrink-0 text-xs text-muted-foreground">
                      {row.hint}
                    </span>
                  ) : null}
                </button>
              )
            })
          )}
        </div>

        {/* Footer — keyboard hints. */}
        <div className="flex items-center gap-3 border-t bg-muted/30 px-4 py-2 text-xs text-muted-foreground">
          <span>↑↓ Navigate</span>
          <span>↵ Open</span>
          <span>Esc Close</span>
        </div>
      </DialogContent>
    </Dialog>
  )
}


export default CommandPalette
