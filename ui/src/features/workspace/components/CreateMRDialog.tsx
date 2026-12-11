import {
  ArrowDown,
  ArrowRight,
  ArrowUp,
  Check,
  FilePlus2,
  GitMerge,
  Send,
  Shield,
  ShieldAlert,
  ShieldCheck,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { cn } from '@/lib/utils'
import {
  formatPremergeQualityMarkdown,
  premergeQualityTone,
  type PremergeQualitySummary,
} from '@/features/workspace/lib/format-premerge-quality'


// CreateMRDialog — workspace «Create MR» modal (T8.4, P8, ADR-024).
//
// Built from the app's Dialog and form parts, like the other push-time
// dialogs (PushPolicyModal, SmellDeltaModal).  The form is intentionally narrow —
// title + description + target branch — because source_branch is
// derived server-side from the task row (api-gateway: T8.4) so a
// stale UI cannot redirect the MR.
//
// Flow:
//   1. Open via the «Create MR» button on the CommitBottomBar push
//      station (visible only after push.isSuccess).
//   2. Operator edits title (required) / description (optional) /
//      target_branch (required, defaulted to project's default
//      branch when caller knows it).
//   3. Submit → useCreateMRTask mutation → on success a toast fires
//      and the modal closes.
//
// The dialog itself is purely presentational — mutation state lives
// in the parent (CommitBottomBar) so an in-flight create-MR retains
// across modal close/reopen if the operator dismisses the dialog
// before the response lands.


export interface CreateMRDialogProps {
  /** When true, the modal is open. */
  open: boolean
  /** Default title — typically seeded from the latest commit subject. */
  defaultTitle?: string
  /** Default target branch — typically the project's default branch. */
  defaultTargetBranch?: string
  /** Source branch — read-only, displayed for confirmation. */
  sourceBranch: string
  /** True while the create-mr mutation is in flight. */
  isPending: boolean
  /** Last error message (verbatim from rag-service / api-gateway). */
  errorMessage?: string
  /**
   * Cached pre-merge quality summary (T11.6.followup-a), or ``null`` when no
   * analysis has run yet. Purely advisory — never gates submission. Computed
   * by the parent from ``useTaskAnalysisReport``; the operator can append it
   * to the description with one click.
   */
  qualitySummary?: PremergeQualitySummary | null
  /** Cancel/dismiss — clears state and closes the modal. */
  onClose: () => void
  /**
   * Fired when the operator clicks Submit with valid input.
   * Body: ``{title, description, target_branch}`` ready to ship to
   * the api-gateway.
   */
  onSubmit: (body: {
    title: string
    description: string
    target_branch: string
  }) => void
}


export function CreateMRDialog({
  open,
  defaultTitle = '',
  defaultTargetBranch = 'main',
  sourceBranch,
  isPending,
  errorMessage,
  qualitySummary,
  onClose,
  onSubmit,
}: CreateMRDialogProps) {
  const [title, setTitle] = useState<string>(defaultTitle)
  const [description, setDescription] = useState<string>('')
  const [target, setTarget] = useState<string>(defaultTargetBranch)
  // Track defaults independently so a fresh open re-seeds without
  // overwriting an operator's in-progress edits during a single open
  // session (the dialog can briefly close + reopen on retry; we want
  // edits to survive that).
  const [seedFor, setSeedFor] = useState<{
    title: string
    target: string
  } | null>(null)

  useEffect(() => {
    if (!open) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- intentional seed-reset effect (see comment above); rule reports on this first setState
      setSeedFor(null)
      return
    }
    const seed = { title: defaultTitle, target: defaultTargetBranch }
    if (
      seedFor === null ||
      seedFor.title !== seed.title ||
      seedFor.target !== seed.target
    ) {
      setSeedFor(seed)
      setTitle(defaultTitle)
      setDescription('')
      setTarget(defaultTargetBranch)
    }
  }, [open, defaultTitle, defaultTargetBranch, seedFor])

  const trimmedTitle = title.trim()
  const trimmedTarget = target.trim()
  const canSubmit =
    trimmedTitle.length > 0 &&
    trimmedTarget.length > 0 &&
    trimmedTarget !== sourceBranch &&
    !isPending

  const handleSubmit = () => {
    if (!canSubmit) return
    onSubmit({
      title: trimmedTitle,
      description: description.trim(),
      target_branch: trimmedTarget,
    })
  }

  // Pre-merge quality (T11.6.followup-a) — advisory only.
  const qualityTone = qualitySummary ? premergeQualityTone(qualitySummary) : null
  const qualityMarkdown = qualitySummary
    ? formatPremergeQualityMarkdown(qualitySummary)
    : ''
  const qualityAppended =
    qualityMarkdown.length > 0 && description.includes(qualityMarkdown)

  const handleAppendQuality = () => {
    if (!qualityMarkdown || qualityAppended) return
    setDescription((prev) =>
      prev.trim() ? `${prev.trimEnd()}\n\n${qualityMarkdown}` : qualityMarkdown,
    )
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) onClose()
      }}
    >
      <DialogContent
        data-testid="create-mr-dialog"
        className="max-h-[90dvh] overflow-y-auto sm:max-w-xl"
      >
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <GitMerge className="h-4 w-4 shrink-0 text-muted-foreground" />
            Open a merge request
          </DialogTitle>
          <DialogDescription className="flex min-w-0 flex-wrap items-center gap-x-1.5">
            <code className="font-mono text-xs text-foreground/80 break-all">{sourceBranch}</code>
            <ArrowRight aria-hidden="true" className="h-3.5 w-3.5 shrink-0" />
            <code data-testid="create-mr-dialog-target-echo" className="font-mono text-xs break-all">
              {trimmedTarget || defaultTargetBranch}
            </code>
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          <div className="space-y-1.5">
            <Label htmlFor="create-mr-title">
              Title <span className="text-destructive">*</span>
            </Label>
            <Input
              id="create-mr-title"
              data-testid="create-mr-dialog-title"
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              disabled={isPending}
              placeholder="feat(scope): summary"
              maxLength={255}
            />
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="create-mr-description">
              Description <span className="font-normal text-muted-foreground">(optional)</span>
            </Label>
            <Textarea
              id="create-mr-description"
              data-testid="create-mr-dialog-description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              rows={5}
              disabled={isPending}
              placeholder="What changed and why."
              className="resize-y text-base sm:text-sm"
            />
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="create-mr-target">
              Target branch <span className="text-destructive">*</span>
            </Label>
            <Input
              id="create-mr-target"
              data-testid="create-mr-dialog-target"
              type="text"
              value={target}
              onChange={(e) => setTarget(e.target.value)}
              disabled={isPending}
              placeholder="main"
              maxLength={255}
              className="font-mono"
            />
            {trimmedTarget && trimmedTarget === sourceBranch ? (
              <p
                data-testid="create-mr-dialog-same-branch-warning"
                className="text-xs text-destructive"
              >
                The target must differ from the source ({sourceBranch}).
              </p>
            ) : null}
          </div>

          {/* Pre-merge quality — advisory (T11.6.followup-a), never gates
              submission. The smell delta reads at a glance: a shield whose
              tone says regressed / clean / unknown, and signed counters
              (↑ introduced = worse, ↓ resolved = better). */}
          <div className="space-y-1.5" data-testid="create-mr-dialog-quality">
            <p className="text-sm font-medium">
              Pre-merge quality <span className="font-normal text-muted-foreground">(advisory)</span>
            </p>
            {qualitySummary ? (
              <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                <span
                  data-testid="create-mr-dialog-quality-pill"
                  data-tone={qualityTone ?? ''}
                  className={cn(
                    'inline-flex items-center gap-2 rounded-md border px-2 py-1 text-xs',
                    qualityTone === 'regressed'
                      && 'border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-300',
                    qualityTone === 'clean'
                      && 'border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400',
                    qualityTone === 'caveat' && 'text-muted-foreground',
                  )}
                >
                  {qualityTone === 'regressed' ? (
                    <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                  ) : qualityTone === 'clean' ? (
                    <ShieldCheck className="h-3.5 w-3.5 shrink-0" />
                  ) : (
                    <Shield className="h-3.5 w-3.5 shrink-0" />
                  )}
                  {qualityTone === 'caveat' ? (
                    <span>Delta vs main unavailable</span>
                  ) : (
                    <>
                      <span
                        className={cn(
                          'inline-flex items-center gap-0.5 tabular-nums',
                          qualitySummary.introduced > 0
                            ? 'text-amber-700 dark:text-amber-400'
                            : 'text-muted-foreground',
                        )}
                      >
                        <ArrowUp className="h-3 w-3" />
                        {qualitySummary.introduced}
                        <span className="ml-0.5 text-muted-foreground">introduced</span>
                      </span>
                      <span
                        className={cn(
                          'inline-flex items-center gap-0.5 tabular-nums',
                          qualitySummary.resolved > 0
                            ? 'text-emerald-700 dark:text-emerald-400'
                            : 'text-muted-foreground',
                        )}
                      >
                        <ArrowDown className="h-3 w-3" />
                        {qualitySummary.resolved}
                        <span className="ml-0.5 text-muted-foreground">resolved</span>
                      </span>
                    </>
                  )}
                </span>

                <span
                  data-testid="create-mr-dialog-quality-counts"
                  className="text-xs text-muted-foreground"
                >
                  Branch <span className="tabular-nums text-foreground">{qualitySummary.taskSmells}</span>
                  {' · '}
                  main <span className="tabular-nums text-foreground">{qualitySummary.mainSmells}</span>
                </span>

                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={handleAppendQuality}
                  disabled={isPending || qualityAppended}
                  data-testid="create-mr-dialog-quality-append"
                  className={cn(
                    'h-7',
                    qualityAppended && 'border-emerald-600/40 text-emerald-700 disabled:opacity-100 dark:text-emerald-400',
                  )}
                >
                  {qualityAppended ? (
                    <>
                      <Check /> Appended
                    </>
                  ) : (
                    <>
                      <FilePlus2 /> Add to description
                    </>
                  )}
                </Button>
              </div>
            ) : (
              <p
                data-testid="create-mr-dialog-quality-empty"
                className="flex items-center gap-1.5 text-xs text-muted-foreground"
              >
                <Shield className="h-3.5 w-3.5 shrink-0 opacity-60" />
                No pre-merge analysis yet — run it on the Quality tab.
              </p>
            )}
          </div>

          {errorMessage ? (
            <div
              data-testid="create-mr-dialog-error"
              role="alert"
              className="rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2 text-xs text-destructive wrap-anywhere"
            >
              <span className="mr-1 font-medium">Error:</span>
              {errorMessage}
            </div>
          ) : null}
        </div>

        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            onClick={onClose}
            disabled={isPending}
            data-testid="create-mr-dialog-cancel"
          >
            Cancel
          </Button>
          <Button
            type="button"
            onClick={handleSubmit}
            disabled={!canSubmit}
            data-testid="create-mr-dialog-submit"
            title={
              isPending
                ? 'Creating MR…'
                : trimmedTitle.length === 0
                  ? 'Title is required'
                  : trimmedTarget.length === 0
                    ? 'Target branch is required'
                    : trimmedTarget === sourceBranch
                      ? 'Target must differ from source'
                      : 'Open merge request on the forge'
            }
          >
            <Send />
            {isPending ? 'Opening…' : 'Open merge request'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export default CreateMRDialog
