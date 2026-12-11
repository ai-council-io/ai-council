import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { Loader2, ArrowRight, AlertTriangle } from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogFooter,
  DialogTitle,
  DialogDescription,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { useProjects } from '@/features/dashboard/api/use-projects'
import {
  useCopyPreview,
  useCopySelection,
  type CopySelectionInput,
  type CopySelectionPreview,
} from '../api/use-copy-selection'
import {
  RUN_COMPLETED,
  RUN_RUNNING,
  rememberImportRun,
  useKnowledgeImportRun,
  type KnowledgeImportRun,
} from '../api/use-knowledge-import-run'
import { KnowledgeImportRunPanel } from './KnowledgeImportRunPanel'
import { RenameList, RepositoryList, UnmappedNotice } from './RepositoryNames'
import { SelectCheckbox } from './SelectCheckbox'

type ItemKind = 'conventions' | 'knowledge'

interface CopyToProjectDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  sourceProjectId: string | undefined
  itemKind: ItemKind
  selectedFqns: string[]
  /** Called once the copy has finished, so the parent can clear its selection. */
  onCopied?: () => void
}

type FlowInput = Omit<CopyToProjectDialogProps, 'open' | 'onOpenChange'>
type Step = 'pick' | 'review' | 'copying'

const KIND_NOUN: Record<ItemKind, string> = {
  conventions: 'conventions',
  knowledge: 'knowledge entries',
}

function serverDetail(err: unknown): string | null {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response
    ?.data?.detail
  return typeof detail === 'string' ? detail : null
}

/**
 * Three-step dialog to copy a selected subset of conventions/knowledge into
 * another project.
 *
 *   1. Pick the target project.
 *   2. Preview: the server classifies each selection as new / update (own prior
 *      copy) / identical / conflict (a foreign same-name entry), read in the
 *      TARGET's repository names, and says which repositories it renames. The
 *      user chooses, for each conflict, whether to overwrite the existing
 *      target entry (default) or skip it.
 *   3. Copy: the server starts a run and the dialog follows it (ADR-215). Closing
 *      the dialog does not stop it; the run is remembered for the target project,
 *      whose Import Knowledge card shows it.
 *
 * The source project is never modified.
 */
export function CopyToProjectDialog({ open, onOpenChange, ...flow }: CopyToProjectDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        {/* Mounted with the content, so every opening starts from the first step: Radix unmounts
            the content when the dialog closes, and a prior run cannot leak in. */}
        <CopyFlow {...flow} onClose={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  )
}

function CopyFlow({ onClose, ...input }: FlowInput & { onClose: () => void }) {
  // The selection the dialog was opened with. The page clears its own once the copy finishes
  // (`onCopied`), while this dialog still shows the run: it keeps naming what it copied.
  const [selectedFqns] = useState(input.selectedFqns)
  const flow = useCopyFlow({ ...input, selectedFqns })
  return (
    <>
      <DialogHeader>
        <DialogTitle>
          Copy {selectedFqns.length} {KIND_NOUN[input.itemKind]} to another project
        </DialogTitle>
        <DialogDescription>{describeStep(flow.step, flow.targetName)}</DialogDescription>
      </DialogHeader>
      <StepBody flow={flow} />
      <DialogFooter>
        <StepFooter flow={flow} onClose={onClose} />
      </DialogFooter>
    </>
  )
}

function describeStep(step: Step, targetName: string): string {
  if (step === 'pick') {
    return 'The selected entries are copied into the target project. The source project is not changed.'
  }
  if (step === 'review') return `Review what will land in ${targetName}, then confirm.`
  return `Copying into ${targetName}. You can close this dialog: the copy keeps running, and ${targetName}'s Import Knowledge card shows it.`
}

type Flow = ReturnType<typeof useCopyFlow>

/** The dialog's state: which step, which target, the preview's answer and the run it started. */
function useCopyFlow({ sourceProjectId, itemKind, selectedFqns, onCopied }: FlowInput) {
  const { data: projectsData } = useProjects()
  const targets = (projectsData?.projects ?? []).filter((p) => p.id !== sourceProjectId)
  const [targetId, setTargetId] = useState('')
  const [step, setStep] = useState<Step>('pick')
  const selection: CopySelectionInput = {
    target_project_id: targetId,
    convention_fqns: itemKind === 'conventions' ? selectedFqns : undefined,
    knowledge_fqns: itemKind === 'knowledge' ? selectedFqns : undefined,
  }
  const review = useCopyReview(sourceProjectId, selection, () => setStep('review'))
  const copy = useCopyRun({
    sourceProjectId,
    selection,
    approved: () => approvedOverwrites(review.preview, review.overwrite),
    onCopied,
    onStarted: () => setStep('copying'),
  })
  const targetName = targets.find((p) => p.id === targetId)?.name ?? ''
  return { step, setStep, targets, targetId, setTargetId, targetName, ...review, ...copy }
}

/** The conflicts the person left checked: these overwrite the target's entry, the rest are skipped. */
function approvedOverwrites(preview: CopySelectionPreview | null, overwrite: Record<string, boolean>) {
  return (preview?.conflicts ?? []).filter((c) => overwrite[c.source_fqn]).map((c) => c.source_fqn)
}

/** Step 2: ask where the selection would land; every conflict starts as "overwrite". */
function useCopyReview(sourceProjectId: string | undefined, selection: CopySelectionInput, onReady: () => void) {
  const previewCopy = useCopyPreview(sourceProjectId)
  const [preview, setPreview] = useState<CopySelectionPreview | null>(null)
  const [overwrite, setOverwrite] = useState<Record<string, boolean>>({})
  const continueToReview = async () => {
    if (!selection.target_project_id) return
    try {
      const res = await previewCopy.mutateAsync(selection)
      setPreview(res)
      // The user's stated intent is to copy; they can uncheck any conflict to skip it.
      setOverwrite(Object.fromEntries(res.conflicts.map((c) => [c.source_fqn, true])))
      onReady()
    } catch (err) {
      toast.error(serverDetail(err) ?? 'Could not preview the copy')
    }
  }
  const toggle = (fqn: string) => setOverwrite((prev) => ({ ...prev, [fqn]: !prev[fqn] }))
  return { preview, overwrite, toggle, continueToReview, previewing: previewCopy.isPending }
}

interface CopyRunInput {
  sourceProjectId: string | undefined
  selection: CopySelectionInput
  approved: () => string[]
  onCopied?: () => void
  onStarted: () => void
}

/** Step 3: start the copy, follow its run, and report a finished copy once. */
function useCopyRun({ sourceProjectId, selection, approved, onCopied, onStarted }: CopyRunInput) {
  const copy = useCopySelection(sourceProjectId)
  const [runId, setRunId] = useState('')
  const targetId = selection.target_project_id
  const { data: run } = useKnowledgeImportRun(targetId, runId)
  const reported = useRef('')
  useEffect(() => {
    if (run?.state === RUN_COMPLETED && run.run_id && reported.current !== run.run_id) {
      reported.current = run.run_id
      onCopied?.()
    }
  }, [run, onCopied])
  const startCopy = async () => {
    try {
      const started = await copy.mutateAsync({ ...selection, overwrite_source_fqns: approved() })
      rememberImportRun(targetId, started.run_id)
      setRunId(started.run_id)
      onStarted()
    } catch (err) {
      toast.error(serverDetail(err) ?? 'Copy failed')
    }
  }
  return { run: run as KnowledgeImportRun | undefined, startCopy, copying: copy.isPending }
}

function StepBody({ flow }: { flow: Flow }) {
  if (flow.step === 'pick') return <PickTarget flow={flow} />
  if (flow.step === 'review') {
    return (
      <div className="space-y-3">
        <CopyReview preview={flow.preview} overwrite={flow.overwrite} onToggleOverwrite={flow.toggle} />
        {flow.preview && <RepositoryNames preview={flow.preview} />}
      </div>
    )
  }
  return (
    <div className="min-w-0">
      <KnowledgeImportRunPanel run={flow.run} />
    </div>
  )
}

function PickTarget({ flow }: { flow: Flow }) {
  return (
    <div className="space-y-2">
      <label htmlFor="copy-target-project" className="text-sm font-medium">
        Target project
      </label>
      <select
        id="copy-target-project"
        value={flow.targetId}
        onChange={(e) => flow.setTargetId(e.target.value)}
        className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm ring-offset-background focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
      >
        <option value="" disabled>
          Select a project…
        </option>
        {flow.targets.map((p) => (
          <option key={p.id} value={p.id}>
            {p.name}
          </option>
        ))}
      </select>
      {flow.targets.length === 0 && (
        <p className="text-xs text-muted-foreground">No other projects to copy into.</p>
      )}
    </div>
  )
}

function StepFooter({ flow, onClose }: { flow: Flow; onClose: () => void }) {
  if (flow.step === 'pick') return <PickFooter flow={flow} onClose={onClose} />
  if (flow.step === 'review') return <ReviewFooter flow={flow} />
  return (
    <Button variant={flow.run?.state === RUN_RUNNING ? 'outline' : 'default'} onClick={onClose}>
      Close
    </Button>
  )
}

function PickFooter({ flow, onClose }: { flow: Flow; onClose: () => void }) {
  return (
    <>
      <Button variant="outline" onClick={onClose}>
        Cancel
      </Button>
      <Button onClick={flow.continueToReview} disabled={!flow.targetId || flow.previewing} className="gap-1">
        {flow.previewing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ArrowRight className="h-3.5 w-3.5" />}
        Continue
      </Button>
    </>
  )
}

function ReviewFooter({ flow }: { flow: Flow }) {
  return (
    <>
      <Button variant="outline" onClick={() => flow.setStep('pick')} disabled={flow.copying}>
        Back
      </Button>
      <Button onClick={flow.startCopy} disabled={flow.copying || !flow.preview} className="gap-1">
        {flow.copying && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
        Copy
      </Button>
    </>
  )
}

function CopyReview({
  preview,
  overwrite,
  onToggleOverwrite,
}: {
  preview: CopySelectionPreview | null
  overwrite: Record<string, boolean>
  onToggleOverwrite: (fqn: string) => void
}) {
  if (!preview) return null
  const cleanN = preview.clean_source_fqns.length
  const ownN = preview.own_copy_source_fqns.length
  // Same name, same body: nothing to decide — the server adopts the entry already there.
  const identicalN = preview.identical_source_fqns.length
  const conflicts = preview.conflicts
  return (
    <div className="space-y-3 text-sm">
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-muted-foreground">
        <span>
          <span className="font-medium text-foreground">{cleanN}</span> new
        </span>
        <span>
          <span className="font-medium text-foreground">{ownN}</span> to update
        </span>
        {identicalN > 0 && (
          <span>
            <span className="font-medium text-foreground">{identicalN}</span>{' '}
            already identical
          </span>
        )}
        <span>
          <span className="font-medium text-foreground">{conflicts.length}</span>{' '}
          {conflicts.length === 1 ? 'conflict' : 'conflicts'}
        </span>
      </div>

      {conflicts.length > 0 && (
        <div className="space-y-2">
          <div className="flex items-center gap-1.5 text-xs text-amber-600 dark:text-amber-400">
            <AlertTriangle className="h-3.5 w-3.5" />
            <span>
              A DIFFERENT entry with the same name already exists in the target.
              Checked rows overwrite it; unchecked rows are skipped.
            </span>
          </div>
          <div className="max-h-56 space-y-1.5 overflow-y-auto rounded-md border p-2">
            {conflicts.map((c) => (
              <label
                key={c.source_fqn}
                className="flex cursor-pointer items-start gap-2 rounded px-1 py-1 hover:bg-accent/50"
              >
                <SelectCheckbox
                  checked={!!overwrite[c.source_fqn]}
                  onToggle={() => onToggleOverwrite(c.source_fqn)}
                  label={`Overwrite ${c.source_label}`}
                  className="mt-0.5"
                />
                <span className="min-w-0 leading-tight">
                  <span className="font-medium">{c.source_label}</span>
                  <span className="text-muted-foreground">
                    {' '}
                    overwrites{' '}
                    <span className="italic">
                      {c.existing_label || c.target_fqn}
                    </span>
                  </span>
                </span>
              </label>
            ))}
          </div>
        </div>
      )}

      {cleanN === 0 && ownN === 0 && identicalN === 0 && conflicts.length === 0 && (
        <p className="text-muted-foreground">Nothing to copy.</p>
      )}
    </div>
  )
}

/** Which repository names the selection's references to code are read in, before it is copied. */
function RepositoryNames({ preview }: { preview: CopySelectionPreview }) {
  const renames = Object.entries(preview.repository_renames ?? {})
  const unmapped = preview.unmapped_repositories ?? []
  if (renames.length === 0 && unmapped.length === 0) return null
  return (
    <div className="space-y-1 text-xs">
      {renames.length > 0 && (
        <p className="text-muted-foreground">
          References to code will be renamed from <RenameList renames={renames} />.
        </p>
      )}
      {unmapped.length > 0 && (
        <UnmappedNotice>
          No repository in the target matches <RepositoryList names={unmapped} />; references to it
          are copied as they are and will not bind.
        </UnmappedNotice>
      )}
    </div>
  )
}
