import { ExternalLink, GitFork, GitMerge, Upload } from 'lucide-react'
import { grantLabel } from '@/features/admin/roles/catalog'
import { ConnectToForgeDialog } from '@/features/projects/components/ConnectToForgeDialog'
import { CreateMRDialog } from '@/features/workspace/components/CreateMRDialog'
import { PushPolicyModal } from '@/features/workspace/components/PushPolicyModal'
import { PushRulesUnreadNote } from '@/features/workspace/components/PushRulesUnreadNote'
import { SmellDeltaModal } from '@/features/workspace/components/SmellDeltaModal'
import { pushSlot, pushStatus, pushTitle } from '@/features/workspace/lib/commit-bar'
import type { MergeRequestFlow, PushFlow } from '@/features/workspace/lib/use-commit-bar'
import { describeUnpushed, type UnpushedReadout } from '@/features/workspace/lib/unpushed'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import { extractApiError } from '@/lib/api-errors'
import type { CommitsAheadBasis } from '@/types/api'

export interface PushAreaProps {
  taskId: string
  branch?: string
  defaultTargetBranch: string
  commitsAhead?: number
  commitsAheadBasis?: CommitsAheadBasis
  forgeLinked?: boolean
  projectId?: string
  /** A commit landed in this browser session; its subject seeds the MR title. */
  committed: boolean
  commitSubject?: string
  pushFlow: PushFlow
  mr: MergeRequestFlow
  mayChangeCode: boolean
  connectForge: { open: boolean; setOpen: (open: boolean) => void }
}

function PushLabel() {
  return (
    <span className="flex items-center gap-1.5 font-medium text-muted-foreground">
      <Upload className="h-3.5 w-3.5 shrink-0 self-center" />
      Push
    </span>
  )
}

/** A provider=local project with no forge repo cannot push or open an MR: offer the link instead. */
function ForgeGate({ projectId, onConnect }: { projectId?: string; onConnect: () => void }) {
  return (
    <div
      data-testid="commit-bottom-bar-forge-gate"
      className="flex flex-wrap items-center justify-between gap-2 border-t px-3 py-2"
    >
      <div className="flex min-w-0 items-baseline gap-2 text-xs">
        <PushLabel />
        <span className="text-amber-700 dark:text-amber-400">Needs a forge</span>
      </div>
      {projectId ? (
        <Button
          type="button"
          variant="outline"
          size="sm"
          data-testid="commit-bottom-bar-connect-forge"
          onClick={onConnect}
          title="Link this local project to a forge repository to push and open merge requests"
          className="border-amber-600/50 text-amber-800 hover:bg-amber-500/10 hover:text-amber-800 dark:text-amber-300 dark:hover:text-amber-300"
        >
          <GitFork />
          Connect a forge
        </Button>
      ) : null}
    </div>
  )
}

function MergeRequestLink({ url, label }: { url: string; label: string }) {
  return (
    <a
      data-testid="commit-bottom-bar-mr-link"
      href={url}
      target="_blank"
      rel="noreferrer noopener"
      className={cn(
        'inline-flex h-8 items-center gap-1.5 rounded-md border px-3 text-xs font-medium',
        'border-emerald-600/50 text-emerald-700 transition-colors hover:bg-emerald-500/10 dark:text-emerald-400',
      )}
    >
      <ExternalLink className="h-3.5 w-3.5" />
      View merge request {label}
    </a>
  )
}

/** After a push lands: open an MR, or — once it exists — link to it instead of a second dialog. */
function MergeRequestAction({ mr }: { mr: MergeRequestFlow }) {
  if (mr.created) return <MergeRequestLink url={mr.created.url} label={mr.created.label} />
  return (
    <Button
      type="button"
      variant="outline"
      size="sm"
      data-testid="commit-bottom-bar-create-mr"
      onClick={mr.open}
      disabled={mr.createMr.isPending}
      title="Open a merge request for the just-pushed branch"
    >
      <GitMerge />
      {mr.createMr.isPending ? 'Opening…' : 'Create merge request'}
    </Button>
  )
}

function PushActions({ pushFlow, mr, title }: { pushFlow: PushFlow; mr: MergeRequestFlow; title: string }) {
  const { push } = pushFlow
  return (
    <div className="flex flex-wrap items-center justify-end gap-2">
      {push.isSuccess ? <MergeRequestAction mr={mr} /> : null}
      <Button
        type="button"
        size="sm"
        data-testid="commit-bottom-bar-push"
        onClick={() => {
          void pushFlow.pushNow([])
        }}
        disabled={push.isPending}
        title={title}
      >
        <Upload />
        {push.isPending ? 'Pushing…' : 'Push'}
      </Button>
    </div>
  )
}

function PushStation(props: PushAreaProps & { unpushed: UnpushedReadout }) {
  const { pushFlow, mr, mayChangeCode, committed, unpushed } = props
  const status = pushStatus(pushFlow.push, pushFlow.policyDetail)
  return (
    <>
      <div
        data-testid="commit-bottom-bar-push-station"
        className="flex flex-wrap items-center justify-between gap-2 border-t px-3 py-2"
      >
        <div className="flex items-baseline gap-2 text-xs">
          <PushLabel />
          <span data-testid="commit-bottom-bar-push-status" className={cn('whitespace-nowrap', status.tone)}>
            {status.label}
          </span>
        </div>
        {!mayChangeCode ? (
          <span className="text-xs text-muted-foreground">
            needs {grantLabel('project_feature', 'code', 'edit')}
          </span>
        ) : (
          <PushActions pushFlow={pushFlow} mr={mr} title={pushTitle(pushFlow.push.isSuccess, committed, unpushed)} />
        )}
      </div>
      <PushRulesUnreadNote result={pushFlow.push.data} />
    </>
  )
}

function MergeRequestDialog({ props }: { props: PushAreaProps }) {
  const { mr, branch } = props
  if (!branch) return null
  const { createMr } = mr
  return (
    <CreateMRDialog
      open={mr.dialogOpen}
      defaultTitle={props.commitSubject ?? ''}
      defaultTargetBranch={props.defaultTargetBranch}
      sourceBranch={branch}
      isPending={createMr.isPending}
      errorMessage={
        createMr.isError && createMr.error instanceof Error
          ? extractApiError(createMr.error, 'Create MR failed')
          : undefined
      }
      qualitySummary={mr.qualitySummary}
      onClose={mr.close}
      onSubmit={(body) => {
        void mr.submit(body)
      }}
    />
  )
}

/** The gates a push can meet, the connect-a-forge dialog, and the Create-MR dialog. */
function PushDialogs({ props }: { props: PushAreaProps }) {
  const { pushFlow, connectForge, projectId } = props
  return (
    <>
      {connectForge.open && projectId ? (
        <ConnectToForgeDialog open onOpenChange={connectForge.setOpen} projectId={projectId} />
      ) : null}
      <PushPolicyModal
        detail={pushFlow.policyDetail}
        isPending={pushFlow.push.isPending}
        onClose={pushFlow.closePolicy}
        onRetry={(confirmedReasons) => {
          void pushFlow.pushNow(confirmedReasons)
        }}
      />
      <SmellDeltaModal detail={pushFlow.smellDeltaDetail} onClose={pushFlow.closeSmellDelta} />
      <MergeRequestDialog props={props} />
    </>
  )
}

/** Push, when there is something to publish or nobody can tell; otherwise only the dialogs. */
export function PushArea(props: PushAreaProps) {
  const unpushed = describeUnpushed(props.commitsAhead, props.commitsAheadBasis, props.branch)
  const slot = pushSlot(props.committed, unpushed, props.branch, props.forgeLinked)
  return (
    <>
      {slot === 'forge-gate' ? (
        <ForgeGate projectId={props.projectId} onConnect={() => props.connectForge.setOpen(true)} />
      ) : slot === 'push' ? (
        <PushStation {...props} unpushed={unpushed} />
      ) : null}
      <PushDialogs props={props} />
    </>
  )
}
