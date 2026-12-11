// The New Task dialog's fields: the numbered step header, the branch inputs, token limits,
// the pre-commit override and the empty-state slab.

import { Link as RouterLink } from 'react-router'
import { AlertTriangle, Check, GitBranch, Loader2, Pencil } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import type { ForgeBranch, Project } from '@/types/api'
import { cn } from '@/lib/utils'
import { isLocalProject, projectBranch, type SectionState } from '../lib/new-task'
import { CAP_KINDS, KIND_LABELS, type CapKind } from '../lib/token-format'

export function SectionHeader({
  num,
  label,
  state,
  summary,
  onChange,
}: {
  num: number
  label: string
  state: SectionState
  summary?: string
  onChange?: () => void
}) {
  return (
    <div className="flex min-w-0 items-center gap-3">
      <span
        aria-hidden="true"
        className={cn(
          'flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-xs font-medium tabular-nums',
          state === 'done'
            ? 'border-emerald-500/50 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400'
            : state === 'active'
              ? 'border-foreground bg-foreground text-background'
              : 'text-muted-foreground',
        )}
      >
        {state === 'done' ? <Check className="h-3.5 w-3.5" /> : num}
      </span>
      <span
        className={cn(
          'shrink-0 text-sm font-semibold',
          state === 'pending' && 'text-muted-foreground',
        )}
      >
        {label}
      </span>
      {summary && (
        <span className="min-w-0 truncate font-mono text-xs text-muted-foreground">
          {summary}
        </span>
      )}
      {onChange && (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          onClick={onChange}
          className="ml-auto h-7 shrink-0 px-2 text-xs"
        >
          <Pencil />
          Change
        </Button>
      )}
    </div>
  )
}


// --------------------------------------------------------------------------- #
// Step 03 — branch                                                            #
// --------------------------------------------------------------------------- #


export function BranchInput({
  branch,
  onChange,
  defaultBranch,
  isLocal,
}: {
  branch: string
  onChange: (b: string) => void
  defaultBranch?: string | null
  /** True when the project's provider is ``local`` — drives the
   *  empty-state hint. For local projects an empty defaultBranch
   *  means state-service couldn't read ``.git/HEAD`` (mount missing
   *  or detached HEAD), so we explicitly tell the user to type the
   *  real branch rather than letting them submit a guess. */
  isLocal?: boolean
}) {
  // For local projects without a detected current_branch, "main" is
  // a misleading placeholder — the column-default has no relationship
  // to what's actually checked out. Show a neutral hint instead.
  const placeholder =
    defaultBranch ?? (isLocal ? 'A branch present in the repo' : 'main')
  return (
    <div className="mt-3 space-y-2">
      <div className="relative">
        <GitBranch className="absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
        <Input
          value={branch}
          onChange={(e) => onChange(e.target.value)}
          placeholder={placeholder}
          aria-label="Branch"
          className="pl-9 font-mono"
          autoFocus
        />
      </div>
      {defaultBranch && branch && branch !== defaultBranch && (
        <p className="text-xs text-muted-foreground">
          Diverging from <code className="font-mono text-foreground/80">{defaultBranch}</code>
        </p>
      )}
      {isLocal && !defaultBranch && (
        <p className="text-xs text-amber-800 dark:text-amber-300">
          Could not detect the checked-out branch — type the branch to work on.
          The workflow refuses a branch that does not exist.
        </p>
      )}
    </div>
  )
}


// --------------------------------------------------------------------------- #
// Step 03b — base-branch field (gitflow new-branch flow)                      #
//                                                                             #
// Forge projects get a real dropdown of remote branches (useForgeBranches).   #
// Local projects have no branch-listing API, so they fall back to the same    #
// free-text BranchInput used for the existing-branch path. While the forge    #
// list is loading — or if it comes back empty / errors — we also fall back    #
// to free-text so the operator is never blocked.                              #
// --------------------------------------------------------------------------- #


export function BaseBranchField({
  project,
  branches,
  loading,
  reauthRequired,
  value,
  onChange,
}: {
  project: Project
  branches: ForgeBranch[]
  loading: boolean
  /** Forge token is dead/absent — show a reconnect CTA (still allow free-text
   *  so the operator isn't blocked if they know the branch name). */
  reauthRequired: boolean
  value: string
  onChange: (b: string) => void
}) {
  const isForge = !isLocalProject(project)

  if (isForge && loading) {
    return (
      <p className="mt-1 flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-3.5 w-3.5 animate-spin" /> Loading branches…
      </p>
    )
  }

  if (isForge && reauthRequired) {
    // Can't list branches (expired/revoked token) — surface a reconnect CTA,
    // but keep a free-text field so a known branch name still works.
    return (
      <div className="space-y-2">
        <div className="flex items-start gap-2 rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
          <p className="text-xs leading-relaxed text-foreground/85">
            Couldn&apos;t load branches — your {project.provider} connection
            expired.{' '}
            <RouterLink
              to="/settings/forges"
              className="font-medium text-amber-700 underline underline-offset-2 dark:text-amber-400"
            >
              Reconnect
            </RouterLink>{' '}
            to pick from the list, or type a branch below.
          </p>
        </div>
        <BranchInput
          branch={value}
          onChange={onChange}
          defaultBranch={projectBranch(project)}
          isLocal={false}
        />
      </div>
    )
  }

  if (isForge && branches.length > 0) {
    return (
      <div className="relative">
        <GitBranch className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
        <select
          value={value}
          onChange={(e) => onChange(e.target.value)}
          aria-label="Base branch"
          className={cn(
            'h-9 w-full rounded-md border border-input bg-background',
            'pl-9 pr-3 font-mono text-base md:text-sm',
            'focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring',
          )}
        >
          {branches.map((b) => (
            <option key={b.name} value={b.name}>
              {b.name}
              {b.protected ? ' (protected)' : ''}
            </option>
          ))}
        </select>
      </div>
    )
  }

  // Local project, or forge list unavailable → free-text fallback.
  return (
    <BranchInput
      branch={value}
      onChange={onChange}
      defaultBranch={projectBranch(project)}
      isLocal={!isForge}
    />
  )
}


// --------------------------------------------------------------------------- #
// Step 04 — optional token limits, one per kind (owner decision 2026-10-28)    #
// --------------------------------------------------------------------------- #


const LIMIT_INPUT_CLASS = cn(
  'h-9 w-full rounded-md border border-input bg-background',
  'px-3 font-mono text-base md:text-sm tabular-nums',
  'focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring',
  // Drop the spinner — it clutters the field.
  '[appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none',
)


function TokenLimitField({
  kind,
  value,
  onChange,
}: {
  kind: CapKind
  value: string
  onChange: (v: string) => void
}) {
  return (
    <div className="min-w-0 space-y-1">
      <Label htmlFor={`task-limit-${kind}`} className="text-xs font-normal text-muted-foreground">
        {KIND_LABELS[kind]}
      </Label>
      <input
        id={`task-limit-${kind}`}
        type="number"
        min="1"
        step="1"
        inputMode="numeric"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder="No limit"
        className={LIMIT_INPUT_CLASS}
      />
    </div>
  )
}


export function TokenLimitsInput({
  value,
  onChange,
}: {
  value: Record<CapKind, string>
  onChange: (v: Record<CapKind, string>) => void
}) {
  return (
    <fieldset className="mt-3 space-y-1.5">
      <legend className="text-sm font-medium">
        Token limits <span className="font-normal text-muted-foreground">(optional)</span>
      </legend>
      <p className="text-xs text-muted-foreground">
        Before each turn, AI Council refuses it once the task has spent a limit you set. A turn that is
        running finishes. Leave a kind empty for no limit.
      </p>
      <div className="grid grid-cols-2 gap-2">
        {CAP_KINDS.map((kind) => (
          <TokenLimitField
            key={kind}
            kind={kind}
            value={value[kind]}
            onChange={(v) => onChange({ ...value, [kind]: v })}
          />
        ))}
      </div>
    </fieldset>
  )
}


// --------------------------------------------------------------------------- #
// Step 04 — pre-commit override (ADR-035, T8.2.d.2.c)                          #
// --------------------------------------------------------------------------- #


export function PrecommitConfigInput({
  lint,
  test,
  runTests,
  onLintChange,
  onTestChange,
  onRunTestsChange,
}: {
  lint: string
  test: string
  runTests: boolean
  onLintChange: (v: string) => void
  onTestChange: (v: string) => void
  onRunTestsChange: (v: boolean) => void
}) {
  const fieldCls = cn(
    'h-9 w-full min-w-0 rounded-md border border-input bg-background',
    'px-3 font-mono text-base md:text-sm',
    'placeholder:font-sans placeholder:text-muted-foreground',
    'focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring',
  )
  return (
    <div className="mt-3 grid grid-cols-[6.5rem_minmax(0,1fr)] items-center gap-x-3 gap-y-2">
      <p className="col-span-2 text-sm font-medium">Pre-commit check</p>
        <Label htmlFor="task-lint-cmd" className="font-normal text-muted-foreground">
          Lint command
        </Label>
        <input
          id="task-lint-cmd"
          value={lint}
          onChange={(e) => onLintChange(e.target.value)}
          placeholder="Project default"
          className={fieldCls}
        />
        <Label htmlFor="task-test-cmd" className="font-normal text-muted-foreground">
          Test command
        </Label>
        <input
          id="task-test-cmd"
          value={test}
          onChange={(e) => onTestChange(e.target.value)}
          placeholder="Project default"
          className={fieldCls}
        />
        <span className="text-sm text-muted-foreground">Run tests</span>
        <span className="flex min-w-0 items-center gap-2">
          <Switch
            checked={runTests}
            onCheckedChange={onRunTestsChange}
            aria-label="Run tests in the pre-commit check"
            data-testid="new-task-run-tests-toggle"
          />
          <span className="text-xs text-muted-foreground">
            {runTests ? 'Runs in the pre-commit check' : 'Linter only — tests can be slow'}
          </span>
        </span>
    </div>
  )
}


// --------------------------------------------------------------------------- #
// Empty-state slabs                                                            #
// --------------------------------------------------------------------------- #


export function EmptyState({
  blocked = false,
  headline,
  body,
  ctaLabel,
  ctaTo,
}: {
  /** True when this blocks the next step (no forge, no VM) — amber, not grey. */
  blocked?: boolean
  headline: string
  body: string
  ctaLabel: string
  ctaTo: string
}) {
  return (
    <div
      className={cn(
        'rounded-lg border p-4',
        blocked ? 'border-amber-500/40 bg-amber-500/10' : 'bg-muted/30',
      )}
    >
      <p className={cn('text-sm font-medium', blocked && 'text-amber-800 dark:text-amber-300')}>
        {headline}
      </p>
      <p className="mt-1 text-sm text-muted-foreground">{body}</p>
      <Button asChild variant="outline" size="sm" className="mt-3">
        <RouterLink to={ctaTo}>{ctaLabel}</RouterLink>
      </Button>
    </div>
  )
}
