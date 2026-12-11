// What the workspace commit bar decides — labels, tones, titles and request bodies —
// as pure functions of the mutation states it reads. ./use-commit-bar.ts holds the
// state and the calls; components/CommitBottomBar*.tsx draw what these return.

import { extractApiError } from '@/lib/api-errors'
import type { PushPolicyViolationDetail } from '@/types/api'
import type { UnpushedReadout } from './unpushed'

export const TONE = {
  pending: 'text-amber-700 dark:text-amber-400',
  error: 'text-destructive',
  done: 'text-emerald-700 dark:text-emerald-400',
  pushed: 'text-sky-700 dark:text-sky-400',
  idle: 'text-muted-foreground',
} as const

/** The slice of a TanStack mutation the bar reads. */
export interface MutationFlags {
  isPending: boolean
  isError: boolean
  isSuccess: boolean
  error?: unknown
}

export interface Pill {
  label: string
  tone: string
}

export function commitStatus(suggest: MutationFlags, commit: MutationFlags, edited: boolean): Pill {
  if (commit.isPending) return { label: 'Committing…', tone: TONE.pending }
  if (suggest.isPending) return { label: 'Generating…', tone: TONE.pending }
  if (commit.isError || suggest.isError) return { label: 'Error', tone: TONE.error }
  if (commit.isSuccess) return { label: 'Committed', tone: TONE.done }
  if (suggest.isSuccess) return { label: edited ? 'Edited' : 'Draft ready', tone: TONE.done }
  return { label: 'No message yet', tone: TONE.idle }
}

export function pushStatus(push: MutationFlags, policy: PushPolicyViolationDetail | null): Pill {
  if (push.isPending) return { label: 'Pushing…', tone: TONE.pending }
  if (push.isSuccess) return { label: 'Pushed', tone: TONE.pushed }
  if (push.isError && policy?.type === 'policy_blocked') {
    return { label: 'Blocked by policy', tone: TONE.error }
  }
  if (push.isError && policy?.type === 'confirmations_missing') {
    return { label: 'Needs your confirmation', tone: TONE.pending }
  }
  if (push.isError) return { label: 'Error', tone: TONE.error }
  return { label: 'Ready', tone: TONE.idle }
}

/**
 * Per-file staging as the parent lifted it into props. Without both counts there is no
 * staging context and the bar commits the whole tree. With everything unticked the commit
 * is refused here: an empty explicit list would reach the agent as "nothing to commit".
 */
export interface Staging {
  active: boolean
  staged: number
  stageable: number
  blocksCommit: boolean
}

export function stagingOf(stagedCount?: number, stageableCount?: number): Staging {
  if (typeof stagedCount !== 'number' || typeof stageableCount !== 'number') {
    return { active: false, staged: 0, stageable: 0, blocksCommit: false }
  }
  return {
    active: true,
    staged: stagedCount,
    stageable: stageableCount,
    blocksCommit: stageableCount > 0 && stagedCount === 0,
  }
}

export function stagedCounter(staging: Staging): Pill & { title: string } {
  const { staged, stageable } = staging
  const all = staged === stageable
  return {
    label: `${staged} / ${stageable} staged`,
    tone: staged === 0 ? TONE.error : all ? TONE.idle : TONE.pending,
    title: all
      ? 'All changed files are staged for commit'
      : `Committing ${staged} of ${stageable} changed files`,
  }
}

export interface CommitGate {
  message: string
  generating: boolean
  committing: boolean
  staging: Staging
}

export function canCommit({ message, generating, committing, staging }: CommitGate): boolean {
  return message.length > 0 && !generating && !committing && !staging.blocksCommit
}

export function commitTitle({ message, generating, committing, staging }: CommitGate): string {
  if (message.length === 0) return 'Commit message is empty'
  if (generating) return 'Wait for the draft to finish generating'
  if (committing) return 'Commit in flight'
  if (staging.blocksCommit) {
    return 'No files selected for commit — tick at least one in the file tree'
  }
  if (staging.active && staging.staged > 0 && staging.staged < staging.stageable) {
    return `Commit ${staging.staged} of ${staging.stageable} changed files`
  }
  return 'Stage and commit every changed file'
}

/** An empty selection means "stage everything": the field is left out of the body. */
function selection<K extends string>(key: K, paths?: string[]): Partial<Record<K, string[]>> {
  return paths && paths.length > 0 ? ({ [key]: paths } as Record<K, string[]>) : {}
}

export function suggestBody(taskId: string, stagedPaths?: string[]) {
  return { task_id: taskId, include_untracked: true, ...selection('paths', stagedPaths) }
}

export function commitBody(taskId: string, message: string, stagedPaths?: string[]) {
  return { task_id: taskId, message, ...selection('staged_paths', stagedPaths) }
}

/**
 * The strip's error: a fresh commit failure wins over a stale generate failure. The server's
 * `detail` is read, not axios' "Request failed with status code 500", which only restates
 * the status.
 */
export function commitBarError(commit: MutationFlags, suggest: MutationFlags): string {
  const commitText = commit.isError ? extractApiError(commit.error, 'Commit failed') : ''
  const suggestText = suggest.isError ? extractApiError(suggest.error, 'Generate failed') : ''
  return commitText || suggestText
}

export function generateLabel(suggest: MutationFlags): string {
  if (suggest.isPending) return 'Generating…'
  return suggest.isSuccess ? 'Regenerate' : 'Generate message'
}

export function messagePlaceholder(generating: boolean, committing: boolean): string {
  if (committing) return 'Committing…'
  return generating ? 'Generating a commit message…' : 'Generate a message, or type your own'
}

/**
 * The push tooltip carries the basis of the count, because it changes what the click
 * means: "3 ahead of the remote", "3 on a branch the remote has never seen" and "count
 * unavailable" are different situations.
 */
export function pushTitle(pushed: boolean, committed: boolean, unpushed: UnpushedReadout): string {
  if (pushed) return 'Re-push (e.g. after additional commits)'
  if (committed) return 'Push the just-landed commit to the remote'
  return `${unpushed.label} — ${unpushed.tail}`
}

/**
 * Which push slot the bar shows. Withholding it needs a CONFIRMED zero: a branch made by
 * `git checkout -b` has no upstream, so "unknown" is the ordinary case, not a reason to hide.
 * A project with no forge gets the connect affordance instead of a push that would 409.
 */
export function pushSlot(
  committed: boolean, unpushed: UnpushedReadout, branch?: string, forgeLinked?: boolean,
): 'forge-gate' | 'push' | null {
  if (!(committed || unpushed.offerPush) || !branch) return null
  return forgeLinked === false ? 'forge-gate' : 'push'
}

export function mergeRequestLabel(result: { number: number; provider_mr_id: string }): string {
  return result.number > 0 ? `#${result.number}` : result.provider_mr_id
}
