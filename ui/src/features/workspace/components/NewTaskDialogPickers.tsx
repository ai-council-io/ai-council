// The New Task dialog's pickers: project, developer VM, agent backend and model.

import { useMemo, useState } from 'react'
import { grantLabel } from '@/features/admin/roles/catalog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { ScrollArea } from '@/components/ui/scroll-area'
import type { DeveloperVM, Project, TaskBackendProvider } from '@/types/api'
import { cn } from '@/lib/utils'
import { providerDisplayName } from '@/lib/forge-providers'
import { BACKEND_LABEL } from '../lib/backend-label'
import { BACKEND_MODELS } from '../lib/backend-models'

interface BackendChoice {
  id: TaskBackendProvider
  label: string
  caption: string
}

// Roadmap P7: three runner backends. Codex/Gemini land in T7; for the
// MVP Claude Code is the only one wired end-to-end on the agent side,
// but listing the others here keeps the UI honest about what's coming.
const BACKEND_CHOICES: readonly BackendChoice[] = [
  { id: 'claude-code', label: BACKEND_LABEL['claude-code'], caption: 'Extended thinking, native MCP' },
  { id: 'codex', label: BACKEND_LABEL.codex, caption: 'GPT-5, Ollama-compatible' },
  { id: 'gemini', label: BACKEND_LABEL.gemini, caption: 'Gemini 2.5 Pro, long context' },
] as const


// --------------------------------------------------------------------------- #
// Step 01 — project                                                           #
// --------------------------------------------------------------------------- #


export function ProjectPicker({
  projects,
  selected,
  onSelect,
  mayStartOn,
}: Readonly<{
  projects: Project[]
  selected: Project | null
  onSelect: (p: Project) => void
  /** `Code · Edit` on the project (ADR-120). A project without it stays in the
   *  list — the member can see it — but cannot be picked, and says why. */
  mayStartOn: (p: Project) => boolean
}>) {
  const [query, setQuery] = useState('')
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return projects
    return projects.filter(
      (p) =>
        p.name.toLowerCase().includes(q) ||
        (p.canonical_url ?? '').toLowerCase().includes(q),
    )
  }, [projects, query])

  return (
    <div className="mt-3 space-y-3">
      <div className="relative">
        <Input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search projects…"
          aria-label="Search projects"
        />
      </div>
      {filtered.length === 0 ? (
        <p className="py-6 text-center text-sm text-muted-foreground">
          {projects.length ? 'No projects match the filter' : 'No projects'}
        </p>
      ) : (
        <ScrollArea className="max-h-56 rounded-md border">
          <ul className="divide-y">
            {filtered.map((p) => {
              const isSelected = p.id === selected?.id
              const allowed = mayStartOn(p)
              return (
                <li key={p.id}>
                  <button
                    type="button"
                    onClick={() => onSelect(p)}
                    disabled={!allowed}
                    title={allowed ? undefined : `Starting a task here needs ${grantLabel('project_feature', 'code', 'edit')}`}
                    className={cn(
                      'flex w-full min-w-0 items-baseline gap-3 px-3 py-2 text-left transition-colors',
                      isSelected ? 'bg-muted' : 'hover:bg-muted/50',
                      'disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:bg-transparent',
                    )}
                  >
                    <span className="min-w-0 flex-1 truncate text-sm font-medium text-foreground">
                      {p.name}
                    </span>
                    <span className="shrink-0 text-xs text-muted-foreground">
                      {providerDisplayName(p.provider)}
                    </span>
                    {p.default_branch && (
                      <code className="hidden shrink-0 font-mono text-xs text-muted-foreground sm:inline">
                        {p.default_branch}
                      </code>
                    )}
                    {!allowed && (
                      <span className="shrink-0 text-xs text-muted-foreground">
                        needs {grantLabel('project_feature', 'code', 'edit')}
                      </span>
                    )}
                  </button>
                </li>
              )
            })}
          </ul>
        </ScrollArea>
      )}
    </div>
  )
}


// --------------------------------------------------------------------------- #
// Step 02 — VM                                                                #
// --------------------------------------------------------------------------- #


function VMStatusGlyph({ status }: { status: DeveloperVM['enrollment_status'] }) {
  const cls =
    status === 'online'
      ? 'bg-emerald-500'
      : status === 'pending'
        ? 'bg-amber-500'
        : 'bg-muted-foreground/40'
  return <span aria-hidden="true" className={cn('h-2 w-2 shrink-0 rounded-full', cls)} />
}


export function VMPicker({
  vms,
  selected,
  onSelect,
}: {
  vms: DeveloperVM[]
  selected: DeveloperVM | null
  onSelect: (vm: DeveloperVM) => void
}) {
  return (
    <ul className="mt-3 space-y-1">
      {vms.map((vm) => {
        const isSelected = vm.id === selected?.id
        const isOnline = vm.enrollment_status === 'online'
        return (
          <li key={vm.id}>
            <button
              type="button"
              onClick={() => isOnline && onSelect(vm)}
              disabled={!isOnline}
              className={cn(
                'flex w-full min-w-0 items-center justify-between gap-3 rounded-md border px-3 py-2 text-left transition-colors',
                isSelected
                  ? 'border-primary bg-muted'
                  : 'border-transparent',
                isOnline
                  ? 'cursor-pointer hover:bg-muted/50'
                  : 'cursor-not-allowed opacity-50',
              )}
            >
              <span className="flex min-w-0 items-center gap-3">
                <VMStatusGlyph status={vm.enrollment_status} />
                <span className="truncate text-sm font-medium text-foreground">
                  {vm.name}
                </span>
              </span>
              <span className="shrink-0 text-xs capitalize text-muted-foreground">
                {vm.enrollment_status}
              </span>
            </button>
          </li>
        )
      })}
    </ul>
  )
}


// --------------------------------------------------------------------------- #
// Step 04 — backend                                                           #
// --------------------------------------------------------------------------- #


export function BackendPicker({
  selected,
  onSelect,
}: {
  selected: TaskBackendProvider
  onSelect: (id: TaskBackendProvider) => void
}) {
  return (
    <div className="mt-3 grid grid-cols-1 gap-1 sm:grid-cols-3">
      {BACKEND_CHOICES.map((b) => {
        const isSelected = b.id === selected
        return (
          <button
            key={b.id}
            type="button"
            onClick={() => onSelect(b.id)}
            aria-pressed={isSelected}
            className={cn(
              'flex flex-col gap-1 rounded-lg border px-3 py-3 text-left transition-colors',
              isSelected
                ? 'border-primary bg-muted'
                : 'hover:bg-muted/50',
            )}
          >
            <span className="text-sm font-medium text-foreground">{b.label}</span>
            <span className="text-xs text-muted-foreground">{b.caption}</span>
          </button>
        )
      })}
    </div>
  )
}


// --------------------------------------------------------------------------- #
// Step 04 — model picker (per-provider) — T7.7                                #
// --------------------------------------------------------------------------- #


export function ModelPicker({
  provider,
  selected,
  onSelect,
}: {
  provider: TaskBackendProvider
  selected: string
  onSelect: (id: string) => void
}) {
  const options = BACKEND_MODELS[provider]
  const selectId = `task-model-${provider}`
  return (
    <div className="mt-3 space-y-1.5">
      <Label htmlFor={selectId}>Model</Label>
      <select
        id={selectId}
        value={selected}
        onChange={(e) => onSelect(e.target.value)}
        className={cn(
          'h-9 w-full rounded-md border border-input bg-background',
          'px-3 font-mono text-base md:text-sm',
          'focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring',
        )}
      >
        {options.map((m) => (
          <option key={m} value={m}>
            {m}
          </option>
        ))}
      </select>
    </div>
  )
}
