// The workspace commit bar's state and its calls to the server. The decisions they apply
// live in ./commit-bar.ts. Every hook here is called by CommitBottomBar above its collapsed
// return, so hiding the bar keeps the typed message, the push result and the MR link.

import { useEffect, useState } from 'react'
import { toast } from 'sonner'
import { useProject } from '@/features/projects/api/use-project'
import { useCanOnProject } from '@/features/projects/lib/use-can-manage-project'
import { extractApiError } from '@/lib/api-errors'
import type { PushPolicyViolationDetail, SmellDeltaViolationDetail } from '@/types/api'
import {
  PushPolicyViolationError,
  SmellDeltaViolationError,
  useCommitTask,
  useCreateMRTask,
  useSuggestCommitMessage,
  useTaskPush,
} from '../api/use-tasks'
import { useRunPreCommitCheck } from '../api/use-run-precommit-check'
import { useTaskAnalysisReport } from '../api/use-task-analysis'
import { summarizePremergeQuality } from './format-premerge-quality'
import { buildCheckCommand, type ResolvedPrecommit } from './precommit-config'
import { commitBody, mergeRequestLabel, suggestBody, type CommitGate, type Staging } from './commit-bar'

type SuggestMutation = ReturnType<typeof useSuggestCommitMessage>
type CommitMutation = ReturnType<typeof useCommitTask>

/** Push and MR are `Code · Edit` on the task's project (ADR-120). An unknown project is left to the server. */
export function useMayChangeCode(projectId?: string): boolean {
  const { data: taskProject } = useProject(projectId)
  const canOnProject = useCanOnProject()
  const projectRef = taskProject ?? (projectId ? { id: projectId, owner_id: null } : undefined)
  return !projectId || canOnProject(projectRef, 'code', 'edit')
}

/** The advisory lint/test run. No command configured: the station and the auto-run are skipped. */
export function usePreCommitCheck(taskId: string, config?: ResolvedPrecommit) {
  const precheck = useRunPreCommitCheck(taskId)
  const checkCommand = config ? buildCheckCommand(config) : ''
  const run = () => {
    if (checkCommand && !precheck.isPending) precheck.mutate(checkCommand)
  }
  return { precheck, checkCommand, run }
}

/**
 * The commit message. Effects rather than mutate-site callbacks: a mutation's success state
 * outlives a remount of the bar, and that cached state must repopulate or clear the draft.
 * Only an accepted commit clears what the person typed.
 */
export function useCommitDraft(suggest: SuggestMutation, commit: CommitMutation) {
  const [draft, setDraft] = useState<string>('')
  const [edited, setEdited] = useState(false)
  useEffect(() => {
    if (suggest.isSuccess && suggest.data) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setDraft(suggest.data.commit_message)
      setEdited(false)
    }
  }, [suggest.isSuccess, suggest.data])
  useEffect(() => {
    if (commit.isSuccess && commit.data) {
      const sha = commit.data.commit_sha.slice(0, 7)
      const badge = commit.data.signed ? ' · signed' : ''
      toast.success(`Committed ${sha} — ${commit.data.commit_subject}${badge}`)
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setDraft('')
      setEdited(false)
    }
  }, [commit.isSuccess, commit.data])
  const edit = (text: string) => {
    setDraft(text)
    setEdited(true)
  }
  return { draft, edited, edit }
}

/** Generate and Commit. The pre-commit check fires alongside a commit and never blocks it. */
export function useCommitComposer(
  taskId: string, stagedPaths: string[] | undefined, staging: Staging, beforeCommit: () => void,
) {
  const suggest = useSuggestCommitMessage()
  const commit = useCommitTask()
  const { draft, edited, edit } = useCommitDraft(suggest, commit)
  const gate: CommitGate = {
    message: draft.trim(), generating: suggest.isPending, committing: commit.isPending, staging,
  }
  const generate = () => suggest.mutate(suggestBody(taskId, stagedPaths))
  const commitDraft = () => {
    if (gate.message.length === 0 || commit.isPending || suggest.isPending) return
    beforeCommit()
    commit.mutate(commitBody(taskId, gate.message, stagedPaths))
  }
  return { suggest, commit, draft, edited, edit, gate, generate, commitDraft }
}

export type CommitComposer = ReturnType<typeof useCommitComposer>

export interface MergeRequestBody {
  title: string
  description: string
  target_branch: string
}

/**
 * The Create-MR dialog and the MR it opened. A failure keeps the dialog open with the error
 * inline, so the drafted body survives a retry. Pre-merge quality reads the CACHED analysis
 * report, and only while the dialog is open: it never starts the minutes-long run.
 */
export function useMergeRequest(taskId: string, branch?: string) {
  const createMr = useCreateMRTask()
  const [dialogOpen, setDialogOpen] = useState(false)
  const [created, setCreated] = useState<{ url: string; label: string } | null>(null)
  const analysisReport = useTaskAnalysisReport(taskId, { enabled: dialogOpen })
  const submit = async (body: MergeRequestBody) => {
    if (!branch) return
    try {
      const result = await createMr.mutateAsync({ task_id: taskId, body })
      const label = mergeRequestLabel(result)
      toast.success(`Opened MR ${label} → ${result.target_branch}`)
      setCreated({ url: result.web_url, label })
      setDialogOpen(false)
    } catch (err) {
      toast.error(`Create MR failed: ${extractApiError(err, 'Create MR failed')}`)
    }
  }
  return {
    createMr, dialogOpen, created, submit,
    qualitySummary: summarizePremergeQuality(analysisReport.data),
    open: () => setDialogOpen(true),
    close: () => { if (!createMr.isPending) setDialogOpen(false) },
    forget: () => setCreated(null),
  }
}

export type MergeRequestFlow = ReturnType<typeof useMergeRequest>

/**
 * The server's gate runs critical smells (no bypass) before policy (per-reason confirmations),
 * so one push raises at most one of the two. Anything else is a toast with the server's reason.
 */
function routePushRefusal(
  err: unknown,
  onSmellDelta: (detail: SmellDeltaViolationDetail) => void,
  onPolicy: (detail: PushPolicyViolationDetail) => void,
) {
  if (err instanceof SmellDeltaViolationError) {
    onSmellDelta(err.detail)
    return
  }
  if (err instanceof PushPolicyViolationError) {
    onPolicy(err.detail)
    return
  }
  toast.error(`Push failed: ${extractApiError(err, 'Push failed')}`)
}

/**
 * Push, and the two gates that can refuse it. The first click confirms nothing; the policy
 * modal re-sends with the reasons the person ticked. A landed push starts a new MR cycle.
 */
export function usePushFlow(taskId: string, branch: string | undefined, onPushed: () => void) {
  const push = useTaskPush()
  const [policyDetail, setPolicyDetail] = useState<PushPolicyViolationDetail | null>(null)
  const [smellDeltaDetail, setSmellDeltaDetail] = useState<SmellDeltaViolationDetail | null>(null)
  const pushNow = async (confirmedReasons: string[] = []) => {
    if (!branch || push.isPending) return
    try {
      const result = await push.mutateAsync({
        task_id: taskId,
        body: { branch, force_push: false, confirmed_reasons: confirmedReasons },
      })
      toast.success(`Pushed ${result.pushed_sha.slice(0, 7)} to ${result.remote_ref}`)
      setPolicyDetail(null)
      setSmellDeltaDetail(null)
      onPushed()
    } catch (err) {
      routePushRefusal(err, setSmellDeltaDetail, setPolicyDetail)
    }
  }
  return {
    push, policyDetail, smellDeltaDetail, pushNow,
    closePolicy: () => setPolicyDetail(null),
    closeSmellDelta: () => setSmellDeltaDetail(null),
  }
}

export type PushFlow = ReturnType<typeof usePushFlow>
