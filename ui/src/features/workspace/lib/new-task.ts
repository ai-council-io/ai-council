// The New Task dialog's decisions, without React: which branch a project starts from, when the
// branch step is ready, which steps are open, and the request the gateway receives — the preview
// and the toast are read off that same request, so they cannot describe a different one.

import type { CreateTaskRequest, DeveloperVM, ForgeProvider, Project, TaskBackendProvider } from '@/types/api'
import { isForge } from '@/lib/forge-providers'
import { precommitOverride } from './precommit-config'
import { parseTokenLimits, type CapKind } from './token-format'

export type SectionState = 'pending' | 'active' | 'done'

/** A project whose repository sits on the AI Council host, not on a forge. */
export function isLocalProject(project: Project): boolean {
  return (project.provider ?? 'local') === 'local'
}

/** The forge the project's repository lives on, or null for a local one. */
export function forgeProviderOf(project: Project | null): ForgeProvider | null {
  return project && isForge(project.provider) ? project.provider : null
}

/**
 * The branch a task on this project starts from, or null when nothing trustworthy is known.
 *
 * A local project offers only its live HEAD (`current_branch`, read by state-service): its
 * `default_branch` is a seed-time 'main' nobody can edit, often absent from the repository, and a
 * task sent there is abandoned. A forge project has no working tree to read, so its default branch
 * is the fallback.
 */
export function projectBranch(project: Project): string | null {
  if (isLocalProject(project)) return project.current_branch ?? null
  return project.current_branch ?? project.default_branch ?? null
}

/**
 * The base to show once a forge's branch list arrived: the current one when listed, else the
 * project's default branch when listed, else the first. Null means keep the current one.
 */
export function snapBase(current: string, listed: readonly string[], defaultBranch?: string | null): string | null {
  if (listed.length === 0 || listed.includes(current)) return null
  return defaultBranch && listed.includes(defaultBranch) ? defaultBranch : listed[0]!
}

export type NewBranchProblem = 'spaces' | 'same-as-base' | null

export interface BranchChoice {
  branch: string
  createNewBranch: boolean
  newBranchName: string
}

export interface BranchReadiness {
  base: string
  newName: string
  /** The branch the task works on: the new one in new-branch mode, else the base itself. */
  workBranch: string
  problem: NewBranchProblem
  ready: boolean
}

export function branchReadiness({ branch, createNewBranch, newBranchName }: BranchChoice): BranchReadiness {
  const base = branch.trim()
  const newName = newBranchName.trim()
  const problem = newBranchProblem(base, newName)
  const ready = createNewBranch ? base.length > 0 && newName.length > 0 && problem === null : base.length > 0
  return { base, newName, workBranch: createNewBranch ? newName : base, problem, ready }
}

function newBranchProblem(base: string, newName: string): NewBranchProblem {
  if (/\s/.test(newName)) return 'spaces'
  if (newName && newName === base) return 'same-as-base'
  return null
}

export interface StepStates {
  project: SectionState
  vm: SectionState
  branch: SectionState
  backend: SectionState
}

export function stepStates(project: Project | null, vm: DeveloperVM | null, branchReady: boolean): StepStates {
  const after = (prerequisite: unknown, done: boolean): SectionState =>
    prerequisite ? (done ? 'done' : 'active') : 'pending'
  return {
    project: project ? 'done' : 'active',
    vm: after(project, Boolean(vm)),
    branch: after(vm, branchReady),
    backend: branchReady ? 'active' : 'pending',
  }
}

export interface ReachedSections {
  /** A forge project the person cannot work on under their own identity: the gate replaces the rest. */
  forgeGate: boolean
  vm: boolean
  /** Project and VM chosen and the forge ready: the branch, agent and preview steps are open. */
  target: { project: Project; vm: DeveloperVM } | null
}

export function reachedSections(project: Project | null, vm: DeveloperVM | null, forge: { provider: ForgeProvider | null; ready: boolean }): ReachedSections {
  return {
    forgeGate: Boolean(project && forge.provider && !forge.ready),
    vm: Boolean(project && forge.ready),
    target: project && vm && forge.ready ? { project, vm } : null,
  }
}

/**
 * Whether the person may go past the project step. A forge project is worked on under the person's
 * own forge identity, so it needs a live connection to that forge. While the connections are still
 * loading nothing is gated: blocking before the answer is known would flash a refusal on the happy path.
 */
export function forgeReady(gate: { forge: boolean; loading: boolean; connected: boolean; reauthRequired: boolean }): boolean {
  if (!gate.forge || gate.loading) return true
  return gate.connected && !gate.reauthRequired
}

export interface NewTaskFields {
  name: string
  backend: TaskBackendProvider
  model: string
  tokenLimits: Record<CapKind, string>
  lint: string
  test: string
  runTests: boolean
}

export function buildCreateTaskRequest(
  target: { project: Project; vm: DeveloperVM },
  readiness: BranchReadiness,
  createNewBranch: boolean,
  fields: NewTaskFields,
): CreateTaskRequest {
  const tokenCaps = parseTokenLimits(fields.tokenLimits)
  const precommit = precommitOverride(fields.lint, fields.test, fields.runTests)
  const name = fields.name.trim()
  return {
    project_id: target.project.id,
    vm_id: target.vm.id,
    branch: readiness.workBranch,
    ...(createNewBranch ? { base_branch: readiness.base } : {}),
    backend_config: {
      provider: fields.backend,
      model: fields.model,
      ...(tokenCaps !== null ? { token_caps: tokenCaps } : {}),
      ...(precommit !== null ? { precommit } : {}),
    },
    // No `name` key at all when none was typed: the column stays NULL until one is set later.
    ...(name ? { name } : {}),
  }
}

/** The line under «Task started on …»: backend, model and branch, and the base it was cut from. */
export function startedDescription(request: CreateTaskRequest): string {
  const config = request.backend_config
  const from = request.base_branch ? ` (from ${request.base_branch})` : ''
  return `${config?.provider} · ${config?.model} · ${request.branch}${from}`
}

const PROJECT_DEFAULT = '"(project default)"'

/** The request as the preview block prints it. */
export function taskPreview(project: Project, vm: DeveloperVM, request: CreateTaskRequest): string {
  const config = request.backend_config
  const caps = config?.token_caps
  const pre = config?.precommit
  const base = request.base_branch !== undefined ? `\n  base_branch   = "${request.base_branch}"` : ''
  return `task "${project.name}" {
  vm            = "${vm.name}"
  branch        = "${request.branch}"${base}
  backend       = "${config?.provider}"
  model         = "${config?.model}"
  token_limits  = ${caps ? JSON.stringify(caps) : '—'}
  lint          = ${pre?.lint_command ? `"${pre.lint_command}"` : PROJECT_DEFAULT}
  test          = ${pre?.test_command ? `"${pre.test_command}"` : PROJECT_DEFAULT}
  run_tests     = ${pre?.run_tests ? 'true' : 'false'}
  canonical_url = "${project.canonical_url ?? '—'}"
}`
}

export type SuggestStatus = 'idle' | 'pending' | 'error' | 'ready'

/**
 * The state of the «suggest» pill. A call that succeeded into a draft that sanitizes to nothing is
 * an error: «Draft ready» over an empty input would say the opposite of what happened.
 */
export function suggestStatus(status: 'idle' | 'pending' | 'error' | 'success', draftUnusable: boolean): SuggestStatus {
  if (status === 'idle') return 'idle'
  if (status === 'pending') return 'pending'
  return status === 'error' || draftUnusable ? 'error' : 'ready'
}
