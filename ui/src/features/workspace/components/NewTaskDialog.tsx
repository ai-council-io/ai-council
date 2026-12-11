import { PlugZap, AlertTriangle, Cpu, Loader2 } from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import {
  branchReadiness, buildCreateTaskRequest, reachedSections, stepStates, taskPreview,
} from '../lib/new-task'
import {
  useBaseBranchOptions, useBranchSuggestion, useForgeGate, useNewTaskForm, useResetOnOpen,
  useStartTask, useTaskTargets,
} from '../lib/use-new-task'
import { providerDisplayName } from '@/lib/forge-providers'
import { AgentStep, BranchStep, ForgeGate, ProjectStep, TaskNameField, VmStep } from './NewTaskDialogSteps'

interface NewTaskDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** Pre-select a project (e.g. when invoked from a project detail page). */
  initialProjectId?: string
}


export function NewTaskDialog({
  open,
  onOpenChange,
  initialProjectId,
}: NewTaskDialogProps) {
  const targets = useTaskTargets()
  const form = useNewTaskForm(open, initialProjectId, targets)
  const forge = useForgeGate(form.state.project)
  const base = useBaseBranchOptions(form.state, (branch) => form.set({ branch }))
  const suggestion = useBranchSuggestion(form.state.name, (newBranchName) => form.set({ newBranchName }))
  const start = useStartTask(onOpenChange)
  useResetOnOpen(open, initialProjectId, () => [start.clearError, suggestion.clear, form.reset].forEach((reset) => reset()))

  const { project, vm } = form.state
  const readiness = branchReadiness(form.state)
  const steps = stepStates(project, vm, readiness.ready)
  const reached = reachedSections(project, vm, forge)
  const task = reached.target && {
    ...reached.target,
    request: buildCreateTaskRequest(reached.target, readiness, form.state.createNewBranch, form.state),
  }
  const submit = () => {
    if (task && readiness.ready) void start.start(task.request, task.vm.name)
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {/* A column of its own: the header and footer stay put, the steps scroll
          between them, and the whole dialog fits a phone's height. */}
      <DialogContent className="flex max-h-[90dvh] flex-col gap-0 overflow-hidden p-0 sm:max-w-2xl">
        <NewTaskHeader />
        <div className="min-h-0 flex-1 space-y-6 overflow-y-auto px-4 py-5 sm:px-6">
          {targets.projectsFailed && <ProjectsLoadError />}
          <TaskNameField value={form.state.name} onChange={(name) => form.set({ name })} />
          <ProjectStep
            targets={targets}
            project={project}
            state={steps.project}
            onSelect={(next) => form.dispatch({ type: 'selectProject', project: next })}
          />
          {reached.forgeGate && <ForgeGate forgeName={providerDisplayName(forge.provider)} />}
          {reached.vm && (
            <VmStep targets={targets} vm={vm} state={steps.vm} onSelect={(next) => form.set({ vm: next })} />
          )}
          {task && (
            <>
              <BranchStep project={task.project} state={steps.branch} form={form} readiness={readiness}
                base={base} suggestion={suggestion} />
              <AgentStep state={steps.backend} form={form} />
              <TaskPreview text={taskPreview(task.project, task.vm, task.request)} />
            </>
          )}
          {start.error && <SubmitError message={start.error} />}
        </div>
        <NewTaskFooter
          pending={start.pending}
          canSubmit={Boolean(task && readiness.ready && !start.pending)}
          onCancel={() => onOpenChange(false)}
          onSubmit={submit}
        />
      </DialogContent>
    </Dialog>
  )
}


function NewTaskHeader() {
  return (
    <DialogHeader className="shrink-0 border-b px-4 py-4 pr-12 sm:px-6">
      <DialogTitle className="flex items-center gap-2">
        <PlugZap className="h-4 w-4 text-muted-foreground" />
        New task
      </DialogTitle>
      <DialogDescription>
        AI Council clones the branch onto your VM, attaches an agent, and
        opens a fresh stand to work in.
      </DialogDescription>
    </DialogHeader>
  )
}


function ProjectsLoadError() {
  return (
    <div className="flex items-start gap-2 rounded-md border border-destructive/40 bg-destructive/5 p-3 text-sm">
      <AlertTriangle className="h-4 w-4 text-destructive mt-0.5 shrink-0" />
      <p>Could not load your projects.</p>
    </div>
  )
}


/**
 * Exactly what the gateway will receive — printed from the request itself. It stays visible
 * whatever the branch's readiness (only the start button waits for it), so toggling new-branch
 * mode does not make the lower half of the dialog vanish.
 */
function TaskPreview({ text }: Readonly<{ text: string }>) {
  return (
    <section className="border-t pt-4">
      <p className="mb-2 text-sm font-medium">Preview</p>
      <pre className="overflow-x-auto rounded-md border bg-muted/30 p-3 font-mono text-xs leading-relaxed">
        {text}
      </pre>
    </section>
  )
}


function SubmitError({ message }: Readonly<{ message: string }>) {
  return (
    <div role="alert" className="flex items-start gap-2 rounded-md border border-destructive/40 bg-destructive/5 p-3 text-sm">
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
      <div className="min-w-0">
        <p className="font-medium text-destructive">Could not start the task</p>
        <p className="mt-1 wrap-anywhere">{message}</p>
      </div>
    </div>
  )
}


function NewTaskFooter({ pending, canSubmit, onCancel, onSubmit }: Readonly<{
  pending: boolean
  canSubmit: boolean
  onCancel: () => void
  onSubmit: () => void
}>) {
  return (
    <DialogFooter className="shrink-0 border-t bg-muted/30 px-4 py-3 sm:px-6">
      <Button type="button" variant="outline" onClick={onCancel}>Cancel</Button>
      <Button type="button" onClick={onSubmit} disabled={!canSubmit}>
        {pending ? (
          <>
            <Loader2 className="animate-spin" /> Starting…
          </>
        ) : (
          <>
            <PlugZap /> Start task
          </>
        )}
      </Button>
    </DialogFooter>
  )
}


// --------------------------------------------------------------------------- #
// Dashboard CTA — small, declarative, matches the existing button row tone   #
// --------------------------------------------------------------------------- #


export function NewTaskDashboardButton({
  onClick,
}: {
  onClick: () => void
}) {
  // Mirrors the visual weight of "From Forge" / "New Project" buttons in
  // DashboardPage so the row stays evenly cadenced. Distinct iconography
  // (Cpu + PlugZap) signals "this acts on a VM" rather than a repo —
  // preventing operators from confusing it with the project-create flow.
  return (
    <Button onClick={onClick} className="gap-2">
      <PlugZap className="h-4 w-4" />
      <span>New Task</span>
      <span className="hidden items-center gap-1 text-xs opacity-70 sm:inline-flex">
        <Cpu className="h-3 w-3" />
        on a VM
      </span>
    </Button>
  )
}

