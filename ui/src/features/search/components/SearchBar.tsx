import { useState, useEffect, useMemo, useRef, useCallback } from 'react'
import { useNavigate } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { ScrollArea } from '@/components/ui/scroll-area'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { ClearSearchButton } from '@/components/common/SearchInput'
import { Search, Folder, FileCode2, Box, FunctionSquare } from 'lucide-react'
import { useSearch } from '../api/use-search'
import type { SearchResultItem } from '@/types/api'
import { MODULE_LABELS, PACKAGE_LABELS } from '@/lib/graph-labels'
import { cn } from '@/lib/utils'

interface SearchBarProps {
  projectId: string | undefined
}


const packageIcon = <Folder className="h-4 w-4 shrink-0 text-amber-500" />
const moduleIcon = <FileCode2 className="h-4 w-4 shrink-0 text-blue-500" />

const NODE_ICONS: Record<string, React.ReactNode> = {
  ...Object.fromEntries(PACKAGE_LABELS.map((l) => [l, packageIcon])),
  ...Object.fromEntries(MODULE_LABELS.map((l) => [l, moduleIcon])),
  Class: <Box className="h-4 w-4 shrink-0 text-purple-500" />,
  Function: <FunctionSquare className="h-4 w-4 shrink-0 text-green-500" />,
}

const GROUP_ORDER = [...PACKAGE_LABELS, ...MODULE_LABELS, 'Class', 'Function']
const GROUP_LABELS: Record<string, string> = {
  ...Object.fromEntries(PACKAGE_LABELS.map((l) => [l, 'Packages'])),
  ...Object.fromEntries(MODULE_LABELS.map((l) => [l, 'Modules'])),
  Class: 'Classes',
  Function: 'Functions',
}

function useDebouncedValue(value: string, delay: number): string {
  const [debounced, setDebounced] = useState(value)
  const timerRef = useRef<ReturnType<typeof setTimeout>>(undefined)

  useEffect(() => {
    timerRef.current = setTimeout(() => setDebounced(value), delay)
    return () => clearTimeout(timerRef.current)
  }, [value, delay])

  return debounced
}

export function SearchBar({ projectId }: SearchBarProps) {
  const navigate = useNavigate()
  const [query, setQuery] = useState('')
  const [focused, setFocused] = useState(false)
  const [activeIndex, setActiveIndex] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)
  const containerRef = useRef<HTMLDivElement>(null)
  const debouncedQuery = useDebouncedValue(query, 200)

  const hasProject = !!projectId
  const showDropdown = focused && (query.length > 0 || !hasProject)

  const { data, isLoading } = useSearch(projectId, debouncedQuery)

  // Group results by node_type
  const grouped = useMemo(() => {
    if (!data?.results) return []
    const map = new Map<string, SearchResultItem[]>()
    for (const item of data.results) {
      const group = map.get(item.node_type) ?? []
      group.push(item)
      map.set(item.node_type, group)
    }
    return GROUP_ORDER
      .filter((type) => map.has(type))
      .map((type) => ({
        type,
        label: GROUP_LABELS[type] ?? type,
        items: map.get(type)!,
      }))
      .concat(
        [...map.entries()]
          .filter(([type]) => !GROUP_ORDER.includes(type))
          .map(([type, items]) => ({ type, label: type, items })),
      )
  }, [data])

  const flatItems = useMemo(() => grouped.flatMap((g) => g.items), [grouped])

  useEffect(() => setActiveIndex(0), [flatItems.length])

  const clearQuery = useCallback(() => {
    setQuery('')
    inputRef.current?.focus()
  }, [])

  const handleSelect = useCallback((fqn: string) => {
    setQuery('')
    setFocused(false)
    inputRef.current?.blur()
    navigate(`/projects/${projectId}/code?fqn=${encodeURIComponent(fqn)}`)
  }, [projectId, navigate])

  // Keyboard navigation
  const handleKeyDown = useCallback((e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setActiveIndex((prev) => Math.min(prev + 1, flatItems.length - 1))
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setActiveIndex((prev) => Math.max(prev - 1, 0))
    } else if (e.key === 'Enter' && flatItems[activeIndex]) {
      e.preventDefault()
      handleSelect(flatItems[activeIndex].fqn)
    } else if (e.key === 'Escape') {
      e.preventDefault()
      setQuery('')
      setFocused(false)
      inputRef.current?.blur()
    }
  }, [flatItems, activeIndex, handleSelect])

  // "/" global shortcut to focus search (GitHub/GitLab convention)
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (e.key !== '/') return
      // Don't trigger when typing in form elements
      const tag = (e.target as HTMLElement).tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
      if ((e.target as HTMLElement).isContentEditable) return
      e.preventDefault()
      inputRef.current?.focus()
      inputRef.current?.select()
    }
    document.addEventListener('keydown', handler)
    return () => document.removeEventListener('keydown', handler)
  }, [])

  // Close dropdown on outside click
  useEffect(() => {
    if (!focused) return
    const handler = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setFocused(false)
      }
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [focused])

  return (
    <div ref={containerRef} className="relative">
      {/* Search input */}
      <div
        className={cn(
          // As wide as the header gives it: the header decides between the breadcrumb and the
          // search (DashboardLayout). A fixed width here overlapped the breadcrumb at tablet widths.
          'flex w-full items-center gap-2 rounded-md border bg-muted/40 px-3 py-1.5 transition-colors',
          focused
            ? 'border-ring bg-background ring-1 ring-ring'
            : 'border-input hover:bg-muted/60 hover:border-muted-foreground/30',
        )}
      >
        <Search className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
        <input
          ref={inputRef}
          type="text"
          placeholder={hasProject ? 'Search entities...' : 'Select a project first'}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onFocus={() => setFocused(true)}
          onKeyDown={handleKeyDown}
          disabled={!hasProject}
          className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground disabled:cursor-not-allowed disabled:opacity-50"
        />
        {isLoading && focused && <LoadingSpinner size={14} />}
        {query ? (
          <ClearSearchButton onClear={clearQuery} className="-my-1 -mr-1.5 h-6 w-6" />
        ) : (
          <kbd className="pointer-events-none hidden h-5 select-none items-center rounded border bg-background/80 px-1.5 font-mono text-[11px] font-medium text-muted-foreground sm:flex">
            /
          </kbd>
        )}
      </div>

      {/* Dropdown results */}
      {showDropdown && (
        <div className="absolute top-full left-0 z-50 mt-1 w-[min(28rem,calc(100vw-2rem))] rounded-md border bg-popover shadow-lg">
          {!hasProject ? (
            <div className="px-4 py-6 text-center text-sm text-muted-foreground">
              Open a project from the Dashboard to search.
            </div>
          ) : debouncedQuery.length < 2 ? (
            <div className="px-4 py-4 text-center text-sm text-muted-foreground">
              <p>Type at least 2 characters to search</p>
              <p className="mt-1 text-xs opacity-60">Packages, modules, classes, functions</p>
            </div>
          ) : grouped.length === 0 && !isLoading ? (
            <div className="px-4 py-6 text-center text-sm text-muted-foreground">
              No results for &ldquo;{debouncedQuery}&rdquo;
            </div>
          ) : (
            <ScrollArea className="max-h-80">
              <div className="py-1">
                {(() => {
                  let flatIdx = 0
                  return grouped.map((group) => (
                    <div key={group.type}>
                      <div className="px-3 py-1.5 text-xs font-medium text-muted-foreground uppercase tracking-wider">
                        {group.label}
                      </div>
                      {group.items.map((item) => {
                        const idx = flatIdx++
                        const isActiveItem = idx === activeIndex
                        return (
                          <button
                            key={item.fqn}
                            type="button"
                            className={cn(
                              'flex w-full items-center gap-2 px-3 py-2 text-sm transition-colors text-left',
                              isActiveItem ? 'bg-accent text-accent-foreground' : 'hover:bg-accent/50',
                            )}
                            onMouseEnter={() => setActiveIndex(idx)}
                            onClick={() => handleSelect(item.fqn)}
                          >
                            {NODE_ICONS[item.node_type] ?? <FileCode2 className="h-4 w-4 shrink-0 text-muted-foreground" />}
                            <span className="min-w-0 flex-1 truncate font-mono text-sm">{item.name}</span>
                            {/* Test code is marked, never hidden (ADR-204). */}
                            {item.is_test === true && (
                              <Badge
                                variant="outline"
                                className="text-[10px] shrink-0 text-muted-foreground"
                                title="Test code — a fixture or a test provider, not production"
                              >
                                test
                              </Badge>
                            )}
                            {item.loc != null && (
                              <Badge variant="outline" className="text-[10px] shrink-0">
                                {item.loc} loc
                              </Badge>
                            )}
                          </button>
                        )
                      })}
                    </div>
                  ))
                })()}
              </div>
            </ScrollArea>
          )}

          {/* Footer hints */}
          {hasProject && debouncedQuery.length >= 2 && grouped.length > 0 && (
            <div className="flex items-center gap-3 border-t px-3 py-1.5 text-[10px] text-muted-foreground">
              <span className="flex items-center gap-1"><kbd className="rounded border px-1">↑↓</kbd> navigate</span>
              <span className="flex items-center gap-1"><kbd className="rounded border px-1">↵</kbd> select</span>
              <span className="flex items-center gap-1"><kbd className="rounded border px-1">esc</kbd> close</span>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
