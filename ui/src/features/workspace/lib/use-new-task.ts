// The New Task dialog's state and its calls to the server. The decisions they apply live in
// ./new-task.ts; these hooks only hold state and talk to the queries.

import { useEffect, useReducer, useState } from 'react'
import { useNavigate } from 'react-router'
import { toast } from 'sonner'
import { useCanOnProject } from '@/features/projects/lib/use-can-manage-project'
import { useProjects } from '@/features/dashboard/api/use-projects'
import { useVMs } from '@/features/settings/vms/api/use-vms'
import { useForgeBranches, useForgeConnectionHealth } from '@/features/projects/api/use-forge-repos'
import { useForgeConnections } from '@/features/settings/forges/api/use-forges'
import { isReauthRequiredError } from '@/lib/forge-errors'
import { extractApiError } from '@/lib/api-errors'
import type { CreateTaskRequest, DeveloperVM, ForgeBranch, Project, TaskBackendProvider } from '@/types/api'
import { useCreateTask, useSuggestBranchName } from '../api/use-tasks'
import { sanitizeBranchName } from './branch-name'
import { defaultModelFor } from './backend-models'
import {
  forgeProviderOf, forgeReady, projectBranch, snapBase, startedDescription, suggestStatus,
  type NewTaskFields,
} from './new-task'
import type { CapKind } from './token-format'

const NO_PROJECTS: Project[] = []
const NO_VMS: DeveloperVM[] = []
const NO_BRANCHES: ForgeBranch[] = []

/** No limit typed for any kind — the dialog's starting state. */
const NO_LIMITS: Record<CapKind, string> = {
  input_tokens: '', output_tokens: '', cache_read_tokens: '', cache_creation_tokens: '',
}

export interface NewTaskFormState extends NewTaskFields {
  project: Project | null
  vm: DeveloperVM | null
  /** The branch worked on; in new-branch mode, the base the new branch is cut from. */
  branch: string
  createNewBranch: boolean
  newBranchName: string
}

type PlainField = Exclude<keyof NewTaskFormState, 'project' | 'backend'>

export type NewTaskAction =
  | { type: 'reset'; project: Project | null }
  /** A project picked or cleared: the VM goes with it, and the branch becomes the new project's own. */
  | { type: 'selectProject'; project: Project | null }
  /** A model belongs to one backend family, so a new backend starts on that family's headline model. */
  | { type: 'setBackend'; backend: TaskBackendProvider }
  | { type: 'set'; patch: Partial<Pick<NewTaskFormState, PlainField>> }

export function initialNewTaskForm(project: Project | null): NewTaskFormState {
  return {
    project, vm: null, branch: project ? (projectBranch(project) ?? '') : '',
    createNewBranch: false, newBranchName: '',
    backend: 'claude-code', model: defaultModelFor('claude-code'), name: '',
    tokenLimits: NO_LIMITS, lint: '', test: '', runTests: false,
  }
}

export function newTaskFormReducer(state: NewTaskFormState, action: NewTaskAction): NewTaskFormState {
  switch (action.type) {
    case 'reset':
      return initialNewTaskForm(action.project)
    case 'selectProject':
      return { ...state, project: action.project, vm: null, branch: action.project ? (projectBranch(action.project) ?? '') : '' }
    case 'setBackend':
      // Picking the backend already chosen keeps the model the person picked within it.
      return action.backend === state.backend ? state : { ...state, backend: action.backend, model: defaultModelFor(action.backend) }
    case 'set':
      return { ...state, ...action.patch }
  }
}

/** The projects and VMs a task can be started on, as the caller may use them. */
export function useTaskTargets() {
  const projectsQuery = useProjects()
  const canOnProject = useCanOnProject()
  const vmsQuery = useVMs()
  // Only a VM the caller may run a task on (`may_run_tasks`, decided by api_gateway/vm_access.py,
  // which refuses a task anywhere else); `Developer VMs · View` alone lists a whole fleet.
  // A revoked VM can never come back online, so it is not offered either.
  const vms = (vmsQuery.data?.vms ?? NO_VMS).filter((v) => v.may_run_tasks)
  return {
    projects: projectsQuery.data?.projects ?? NO_PROJECTS,
    projectsLoading: projectsQuery.isLoading,
    projectsFailed: projectsQuery.isError,
    // A task is started with `Code · Edit` on its project (tasks.py, ADR-120).
    mayStartOn: (p: Project) => canOnProject(p, 'code', 'edit'),
    vmsLoading: vmsQuery.isLoading,
    selectableVms: vms.filter((v) => v.enrollment_status !== 'revoked'),
    hasOnlineVm: vms.some((v) => v.enrollment_status === 'online'),
  }
}

export type TaskTargets = ReturnType<typeof useTaskTargets>

export function useNewTaskForm(open: boolean, initialProjectId: string | undefined, targets: TaskTargets) {
  const [state, dispatch] = useReducer(newTaskFormReducer, null, initialNewTaskForm)
  const initialProject = () => {
    const match = initialProjectId ? targets.projects.find((p) => p.id === initialProjectId) : undefined
    return match && targets.mayStartOn(match) ? match : null
  }
  // The dialog may open before the projects have loaded: pick the initial project once they arrive,
  // unless the person has already picked one by hand.
  useEffect(() => {
    if (!open || !initialProjectId || state.project) return
    const match = initialProject()
    if (match) dispatch({ type: 'selectProject', project: match })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initialProjectId, targets.projects])
  return {
    state,
    dispatch,
    set: (patch: Extract<NewTaskAction, { type: 'set' }>['patch']) => dispatch({ type: 'set', patch }),
    reset: () => dispatch({ type: 'reset', project: initialProject() }),
  }
}

export type NewTaskForm = ReturnType<typeof useNewTaskForm>

/** Runs `reset` each time the dialog opens, and when it is reopened for another project. */
export function useResetOnOpen(open: boolean, initialProjectId: string | undefined, reset: () => void) {
  useEffect(() => {
    if (open) reset()
    // Only the open/close transition resets: a refetch of the lists mid-session must not.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initialProjectId])
}

/**
 * Whether the person may work on the project under their own forge identity: the workspace clones
 * and pushes as them, so a forge project needs a live connection to its forge (M7).
 */
export function useForgeGate(project: Project | null) {
  const provider = forgeProviderOf(project)
  const connections = useForgeConnections()
  const connected = provider !== null && (connections.data?.connections ?? []).some((c) => c.provider === provider)
  // A token's liveness is asked only once a connection exists, as Settings → Git Forges does.
  const health = useForgeConnectionHealth(connected ? provider : null)
  return {
    provider,
    ready: forgeReady({
      forge: provider !== null,
      loading: connections.isLoading,
      connected,
      reauthRequired: health.data?.status === 'reauth_required',
    }),
  }
}

/**
 * The forge's branches to cut a new branch from. Listed only in new-branch mode on a forge project;
 * a local project has no branch-listing API and keeps the free-text field.
 */
export function useBaseBranchOptions(state: NewTaskFormState, setBranch: (branch: string) => void) {
  const on = state.createNewBranch
  const query = useForgeBranches(
    on ? forgeProviderOf(state.project) : null,
    on ? (state.project?.provider_project_id ?? null) : null,
  )
  const branches = query.data?.branches ?? NO_BRANCHES
  // A <select> showing a value missing from its options renders blank: once the list arrives, move
  // the base onto a listed branch. Only the list arriving or the mode flipping moves it, never an edit.
  useEffect(() => {
    if (!state.createNewBranch) return
    const next = snapBase(state.branch, branches.map((b) => b.name), state.project?.default_branch)
    if (next !== null) setBranch(next)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state.createNewBranch, branches])
  return { branches, loading: query.isLoading, reauthRequired: isReauthRequiredError(query.error) }
}

export type BaseBranchOptions = ReturnType<typeof useBaseBranchOptions>

const UNUSABLE_DRAFT = 'Draft unusable — type the branch name manually'

/**
 * «Suggest»: a branch name drafted from the task name by a one-shot model run on the host's
 * agent-job-worker. A failure stays beside the input as the server's own words, not in a toast.
 */
export function useBranchSuggestion(taskName: string, onDraft: (branch: string) => void) {
  const mutation = useSuggestBranchName()
  // The call succeeded but its draft sanitizes to nothing (non-latin or punctuation only).
  const [draftUnusable, setDraftUnusable] = useState(false)
  const title = taskName.trim()
  const run = async () => {
    if (!title || mutation.isPending) return
    setDraftUnusable(false)
    const draft = await sanitizedDraft(mutation, title)
    if (draft) onDraft(draft)
    else if (draft === '') setDraftUnusable(true)
  }
  const clear = () => {
    setDraftUnusable(false)
    mutation.reset()
  }
  return {
    run,
    clear,
    hasTitle: Boolean(title),
    pending: mutation.isPending,
    succeeded: mutation.isSuccess,
    status: suggestStatus(mutation.status, draftUnusable),
    banner: suggestBanner(mutation, draftUnusable),
    /** Typing takes over from the last draft: its pill and banner go. */
    edited: () => {
      if (mutation.status !== 'idle') clear()
    },
  }
}

type SuggestMutation = ReturnType<typeof useSuggestBranchName>

/** The draft as a git ref ('' when nothing of it survives), or null when the call failed. */
async function sanitizedDraft(mutation: SuggestMutation, title: string): Promise<string | null> {
  try {
    return sanitizeBranchName((await mutation.mutateAsync({ task_title: title })).branch_name)
  } catch {
    // The mutation's own error state carries the cause to the banner.
    return null
  }
}

/** The sentence beside the input: the server's own words when the call failed, else why a draft is unusable. */
function suggestBanner(mutation: SuggestMutation, draftUnusable: boolean): string | null {
  if (mutation.isError) return extractApiError(mutation.error, 'branch name generation failed')
  return draftUnusable ? UNUSABLE_DRAFT : null
}

export type BranchSuggestion = ReturnType<typeof useBranchSuggestion>

/**
 * Creates the task. Nothing the person typed is cleared on a refusal: the dialog stays open with
 * the server's reason, and only a success closes it.
 */
export function useStartTask(onOpenChange: (open: boolean) => void) {
  const navigate = useNavigate()
  const createTask = useCreateTask()
  const [error, setError] = useState<string | null>(null)
  const start = async (request: CreateTaskRequest, vmName: string) => {
    setError(null)
    try {
      const resp = await createTask.mutateAsync(request)
      onOpenChange(false)
      toast.success(`Task started on ${vmName}`, { description: startedDescription(request) })
      navigate(`/workspace/tasks/${resp.task.id}`)
    } catch (err) {
      const message = extractApiError(err, 'Unknown error')
      setError(message)
      toast.error(`Could not create task: ${message}`)
    }
  }
  return { start, pending: createTask.isPending, error, clearError: () => setError(null) }
}
