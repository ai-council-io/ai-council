// The New Task dialog's steps, in order: the optional name, then project → VM → branch → agent.

import { GitBranch, Loader2, Sparkles } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import type { DeveloperVM, Project } from '@/types/api'
import { cn } from '@/lib/utils'
import {
  isLocalProject, projectBranch, type BranchReadiness, type SectionState, type SuggestStatus,
} from '../lib/new-task'
import type {
  BaseBranchOptions, BranchSuggestion, NewTaskForm, TaskTargets,
} from '../lib/use-new-task'
import {
  BaseBranchField, BranchInput, EmptyState, PrecommitConfigInput, SectionHeader, TokenLimitsInput,
} from './NewTaskDialogFields'
import { BackendPicker, ModelPicker, ProjectPicker, VMPicker } from './NewTaskDialogPickers'

/** Optional, and not a numbered step: a label to give the task before configuring it, if wanted. */
export function TaskNameField({ value, onChange }: Readonly<{ value: string; onChange: (v: string) => void }>) {
  return (
    <section data-testid="new-task-name-section" className="space-y-1.5">
      <Label htmlFor="new-task-name">
        Name <span className="font-normal text-muted-foreground">(optional)</span>
      </Label>
      <Input
        id="new-task-name"
        data-testid="new-task-name-input"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder="e.g. Add OAuth login"
        maxLength={200}
      />
      <p className="text-xs text-muted-foreground">
        Leave blank to start without a name — you can add one later.
      </p>
    </section>
  )
}

function NoProjectsYet() {
  return (
    <EmptyState
      headline="No projects yet"
      body="Connect a forge or import a local repository on the Projects page before starting a task."
      ctaLabel="Open Projects"
      ctaTo="/"
    />
  )
}

function LoadingLine({ what }: Readonly<{ what: string }>) {
  return (
    <p className="mt-3 flex items-center gap-2 text-sm text-muted-foreground">
      <Loader2 className="h-3.5 w-3.5 animate-spin" /> Loading {what}…
    </p>
  )
}

export function ProjectStep({ targets, project, state, onSelect }: Readonly<{
  targets: TaskTargets
  project: Project | null
  state: SectionState
  onSelect: (project: Project | null) => void
}>) {
  if (!targets.projectsLoading && targets.projects.length === 0) return <NoProjectsYet />
  const active = state === 'active'
  return (
    <section>
      <SectionHeader
        num={1}
        label="Project"
        state={state}
        summary={project?.name}
        onChange={project ? () => onSelect(null) : undefined}
      />
      {active && (
        <ProjectPicker projects={targets.projects} mayStartOn={targets.mayStartOn} selected={project} onSelect={onSelect} />
      )}
      {targets.projectsLoading && active && <LoadingLine what="projects" />}
    </section>
  )
}

/** A forge project the person has no live connection to: nothing past the project step can run. */
export function ForgeGate({ forgeName }: Readonly<{ forgeName: string }>) {
  return (
    <section>
      <EmptyState
        blocked
        headline="Forge not connected"
        body={`Connect your ${forgeName} account before taking tasks on this project — the workspace clones and pushes under your identity.`}
        ctaLabel="Connect a forge"
        ctaTo="/settings/forges"
      />
    </section>
  )
}

export function VmStep({ targets, vm, state, onSelect }: Readonly<{
  targets: TaskTargets
  vm: DeveloperVM | null
  state: SectionState
  onSelect: (vm: DeveloperVM | null) => void
}>) {
  return (
    <section>
      <SectionHeader
        num={2}
        label="Developer VM"
        state={state}
        summary={vm?.name}
        onChange={vm ? () => onSelect(null) : undefined}
      />
      {state === 'active' && <VmChoice targets={targets} selected={vm} onSelect={onSelect} />}
    </section>
  )
}

function VmChoice({ targets, selected, onSelect }: Readonly<{
  targets: TaskTargets
  selected: DeveloperVM | null
  onSelect: (vm: DeveloperVM) => void
}>) {
  if (targets.vmsLoading) return <LoadingLine what="VMs" />
  if (!targets.hasOnlineVm) {
    return (
      <div className="mt-3">
        <EmptyState
          blocked
          headline="No VM is online"
          body={
            targets.selectableVms.length === 0
              ? 'Enrol a developer VM before starting a task. The install command lives in Settings.'
              : 'You have VMs but none are online right now. Boot one or reinstall the agent.'
          }
          ctaLabel="Manage developer VMs"
          ctaTo="/settings/vms"
        />
      </div>
    )
  }
  return <VMPicker vms={targets.selectableVms} selected={selected} onSelect={onSelect} />
}

export interface BranchStepProps {
  project: Project
  state: SectionState
  form: NewTaskForm
  readiness: BranchReadiness
  base: BaseBranchOptions
  suggestion: BranchSuggestion
}

/**
 * The branch input stays mounted while the person types: a free-text field must not collapse into
 * a «done» summary the way a click-to-pick step does, or the first keystroke closes it.
 */
export function BranchStep(props: Readonly<BranchStepProps>) {
  const { project, state, form } = props
  return (
    <section>
      <SectionHeader num={3} label="Branch" state={state} />
      <CreateBranchToggle
        checked={form.state.createNewBranch}
        onChange={(createNewBranch) => form.set({ createNewBranch })}
      />
      {form.state.createNewBranch ? (
        <NewBranchFields {...props} />
      ) : (
        <BranchInput
          branch={form.state.branch}
          onChange={(branch) => form.set({ branch })}
          defaultBranch={projectBranch(project)}
          isLocal={isLocalProject(project)}
        />
      )}
    </section>
  )
}

/** Commit onto the branch below, or cut a new branch off it (gitflow). */
function CreateBranchToggle({ checked, onChange }: Readonly<{ checked: boolean; onChange: (on: boolean) => void }>) {
  return (
    <label className="mt-3 flex flex-wrap items-center gap-x-2.5 gap-y-1">
      <Switch
        checked={checked}
        onCheckedChange={onChange}
        data-testid="new-task-create-branch-toggle"
      />
      <span className="text-sm font-medium">Create a new branch</span>
      <span className="text-xs text-muted-foreground">
        {checked ? 'Off the base below' : 'Commits go onto the branch below'}
      </span>
    </label>
  )
}

function NewBranchFields({ project, form, readiness, base, suggestion }: Readonly<BranchStepProps>) {
  return (
    <div className="mt-3 space-y-3">
      <div className="space-y-1.5">
        <p className="text-sm font-medium">Base branch</p>
        <BaseBranchField
          project={project}
          branches={base.branches}
          loading={base.loading}
          reauthRequired={base.reauthRequired}
          value={form.state.branch}
          onChange={(branch) => form.set({ branch })}
        />
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="new-task-new-branch">New branch</Label>
        <NewBranchInputRow form={form} suggestion={suggestion} />
        <SuggestBranchStatus suggestion={suggestion} />
        <NewBranchHint readiness={readiness} repositories={project.repositories?.length ?? 0} />
      </div>
    </div>
  )
}

function NewBranchInputRow({ form, suggestion }: Readonly<{ form: NewTaskForm; suggestion: BranchSuggestion }>) {
  return (
    <div className="flex items-center gap-2">
      <div className="relative flex-1">
        <GitBranch className="absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
        <Input
          id="new-task-new-branch"
          data-testid="new-task-new-branch-input"
          value={form.state.newBranchName}
          onChange={(e) => {
            form.set({ newBranchName: e.target.value })
            suggestion.edited()
          }}
          placeholder="feature/your-change"
          className="pl-9 font-mono"
        />
      </div>
      <SuggestBranchButton suggestion={suggestion} />
    </div>
  )
}

function suggestButtonLabel(suggestion: BranchSuggestion): string {
  if (suggestion.pending) return 'Generating…'
  return suggestion.succeeded ? 'Regenerate' : 'Suggest'
}

function SuggestBranchButton({ suggestion }: Readonly<{ suggestion: BranchSuggestion }>) {
  return (
    <Button
      type="button"
      variant="outline"
      data-testid="new-task-suggest-branch"
      onClick={suggestion.run}
      disabled={!suggestion.hasTitle || suggestion.pending}
      title={suggestion.hasTitle ? 'Draft a branch name from the task name' : 'Type a task name first'}
      className="shrink-0"
    >
      {suggestion.pending ? <Loader2 className="animate-spin" /> : <Sparkles />}
      {suggestButtonLabel(suggestion)}
    </Button>
  )
}

const SUGGEST_PILL: Record<Exclude<SuggestStatus, 'idle'>, { text: string; tone: string }> = {
  pending: { text: 'Generating…', tone: 'text-amber-700 dark:text-amber-400' },
  error: { text: 'Error', tone: 'text-destructive' },
  ready: { text: 'Draft ready', tone: 'text-emerald-700 dark:text-emerald-400' },
}

function SuggestBranchStatus({ suggestion }: Readonly<{ suggestion: BranchSuggestion }>) {
  const pill = suggestion.status === 'idle' ? null : SUGGEST_PILL[suggestion.status]
  return (
    <>
      {pill && (
        <p data-testid="new-task-suggest-branch-status" className={cn('text-xs font-medium', pill.tone)}>
          {pill.text}
        </p>
      )}
      {suggestion.banner && (
        <div
          data-testid="new-task-suggest-branch-error"
          role="alert"
          className="rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2 text-xs text-destructive wrap-anywhere"
        >
          <span className="mr-1 font-medium">Error:</span>
          {suggestion.banner}
        </div>
      )}
    </>
  )
}

const BRANCH_PROBLEM_TEXT = {
  spaces: 'A branch name can’t contain spaces',
  'same-as-base': 'The new branch must differ from the base',
} as const

function NewBranchHint({ readiness, repositories }: Readonly<{ readiness: BranchReadiness; repositories: number }>) {
  if (readiness.problem) {
    return <p className="text-xs text-amber-800 dark:text-amber-300">{BRANCH_PROBLEM_TEXT[readiness.problem]}</p>
  }
  if (!readiness.base) return null
  return (
    <p className="text-xs text-muted-foreground">
      Branches off <code className="font-mono text-foreground/80">{readiness.base}</code>
      {repositories >= 2 && (
        <>
          {' '}— created in all{' '}
          {repositories} repositories
        </>
      )}
    </p>
  )
}

export function AgentStep({ state, form }: Readonly<{ state: SectionState; form: NewTaskForm }>) {
  const f = form.state
  return (
    <section>
      <SectionHeader num={4} label="Agent" state={state} />
      <BackendPicker selected={f.backend} onSelect={(backend) => form.dispatch({ type: 'setBackend', backend })} />
      <ModelPicker provider={f.backend} selected={f.model} onSelect={(model) => form.set({ model })} />
      <TokenLimitsInput value={f.tokenLimits} onChange={(tokenLimits) => form.set({ tokenLimits })} />
      <PrecommitConfigInput
        lint={f.lint}
        test={f.test}
        runTests={f.runTests}
        onLintChange={(lint) => form.set({ lint })}
        onTestChange={(test) => form.set({ test })}
        onRunTestsChange={(runTests) => form.set({ runTests })}
      />
    </section>
  )
}
