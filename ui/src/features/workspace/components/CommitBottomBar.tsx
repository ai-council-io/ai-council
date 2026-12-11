import { useState } from 'react'
import { PreCommitCheckStation } from '@/features/workspace/components/PreCommitCheckStation'
import { stagingOf } from '@/features/workspace/lib/commit-bar'
import {
  useCommitComposer,
  useMayChangeCode,
  useMergeRequest,
  usePreCommitCheck,
  usePushFlow,
} from '@/features/workspace/lib/use-commit-bar'
import type { ResolvedPrecommit } from '@/features/workspace/lib/precommit-config'
import type { CommitsAheadBasis } from '@/types/api'
import { CollapsedCommitBar, CommitComposerBody, CommitHeader } from './CommitBottomBarComposer'
import { PushArea } from './CommitBottomBarPush'


// The workspace task's commit slot: message (typed or generated), commit, the advisory
// pre-commit check, push and the merge request. State and calls live in
// lib/use-commit-bar.ts, decisions in lib/commit-bar.ts; this component assembles them.
// Placement is the parent's (FilesModePane), so the bar draws no outer border of its own.


export interface CommitBottomBarProps {
  /** Required — the task whose working-tree diff we'll summarise. */
  taskId: string
  /**
   * Branch the operator is working on.  Required for the Push slot
   * (T8.3.5.b.2) — `useTaskPush` ships it as the request body.
   * The Workspace TaskDetailPage already knows this from the task
   * row; bottom bar receives it as a prop rather than re-fetching.
   * Optional during the migration window — when absent, the Push
   * slot stays hidden after commit.
   */
  branch?: string
  /**
   * Project's default branch (e.g. ``main``, ``develop``).  Used as
   * the seed for the Create-MR dialog's target field (T8.4).  When
   * absent, the dialog falls back to ``main``.
   */
  defaultTargetBranch?: string
  /** Default false → the bar is collapsible (operators may hide it
   *  when they don't intend to commit). Future T8.2.d may flip the
   *  default once the bottom bar earns its always-on slot. */
  defaultOpen?: boolean
  /**
   * Effective per-file staging selection.  ``undefined`` (or empty)
   * means "stage everything" — the agent runs ``git add -A`` and
   * commits the whole working tree.  When non-empty, only those
   * paths land in the commit; the rest stay dirty for a follow-up.
   *
   * ``stagedCount`` / ``stageableCount`` drive the inline counter
   * (e.g. "committing 2 of 5 files") so the operator sees what
   * they're about to land BEFORE they click the button.
   */
  stagedPaths?: string[]
  stagedCount?: number
  stageableCount?: number
  /**
   * Local commits on ``branch`` that haven't been pushed to its
   * upstream tracking ref yet.  When ``> 0``, the push station stays
   * available even without a fresh in-session commit — operators
   * coming back to a stale task should be able to publish what they
   * already landed.  ``-1`` (or ``undefined``) means "unknown"; the station
   * is still offered — only a confirmed zero withholds it.
   */
  commitsAhead?: number
  /**
   * WHICH reference ``commitsAhead`` was measured against.  A count without
   * its basis is not interpretable, and the button's own label depends on it:
   * "ahead of the remote" and "branch not on the remote yet" ask for the same
   * click but mean different things.
   */
  commitsAheadBasis?: CommitsAheadBasis
  /**
   * Resolved pre-commit check config (ADR-035, T8.2.d.2.e) — task override
   * merged over the project default by ``resolvePrecommitConfig`` in
   * TaskDetailPage. When it yields no command, the pre-commit station stays
   * hidden. Optional during the migration window.
   */
  precommitConfig?: ResolvedPrecommit
  /**
   * Whether the task's project is linked to a forge (Tier 2). When
   * explicitly ``false``, the project is ``provider=local`` with no forge
   * repo, so push / MR are impossible — the push station is replaced by a
   * "connect a forge" affordance opening ``ConnectToForgeDialog``. ``true``
   * or ``undefined`` (migration window / unknown) keeps the push station,
   * preserving today's behaviour.
   */
  forgeLinked?: boolean
  /** Owning project id — required to open the connect-to-forge dialog from
   *  the push-gate affordance. */
  projectId?: string
}


export function CommitBottomBar(props: CommitBottomBarProps) {
  const { taskId, branch, defaultOpen = true, stagedPaths, precommitConfig, projectId } = props
  const [open, setOpen] = useState<boolean>(defaultOpen)
  const [connectForgeOpen, setConnectForgeOpen] = useState(false)
  const check = usePreCommitCheck(taskId, precommitConfig)
  const staging = stagingOf(props.stagedCount, props.stageableCount)
  const composer = useCommitComposer(taskId, stagedPaths, staging, check.run)
  const mr = useMergeRequest(taskId, branch)
  const pushFlow = usePushFlow(taskId, branch, mr.forget)
  const mayChangeCode = useMayChangeCode(projectId)

  if (!open) return <CollapsedCommitBar onOpen={() => setOpen(true)} />
  return (
    <div data-testid="commit-bottom-bar" className="h-full flex flex-col bg-background">
      <CommitHeader composer={composer} staging={staging} onHide={() => setOpen(false)} />
      <CommitComposerBody composer={composer} staging={staging} />
      <PreCommitCheckStation checkCommand={check.checkCommand} onRun={check.run} state={check.precheck} />
      <PushArea
        {...props}
        defaultTargetBranch={props.defaultTargetBranch ?? 'main'}
        committed={composer.commit.isSuccess}
        commitSubject={composer.commit.data?.commit_subject}
        pushFlow={pushFlow}
        mr={mr}
        mayChangeCode={mayChangeCode}
        connectForge={{ open: connectForgeOpen, setOpen: setConnectForgeOpen }}
      />
    </div>
  )
}


export default CommitBottomBar
