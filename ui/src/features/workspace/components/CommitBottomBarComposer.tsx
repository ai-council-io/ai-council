import { GitCommit, ShieldCheck, Sparkles } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import {
  canCommit,
  commitBarError,
  commitStatus,
  commitTitle,
  generateLabel,
  messagePlaceholder,
  stagedCounter,
  type Staging,
} from '@/features/workspace/lib/commit-bar'
import type { CommitComposer } from '@/features/workspace/lib/use-commit-bar'

interface ComposerProps {
  composer: CommitComposer
  staging: Staging
}

export function CollapsedCommitBar({ onOpen }: { onOpen: () => void }) {
  return (
    <div className="shrink-0 bg-background">
      <button
        type="button"
        data-testid="commit-bottom-bar-collapsed"
        onClick={onOpen}
        className={cn(
          'flex w-full items-center gap-2 px-3 py-2 text-left text-xs',
          'text-muted-foreground transition-colors hover:bg-muted/40 hover:text-foreground',
        )}
      >
        <GitCommit className="h-3.5 w-3.5 shrink-0" />
        <span className="font-medium">Commit</span>
        <span className="text-muted-foreground/70">Show</span>
      </button>
    </div>
  )
}

function StagedCounter({ staging }: { staging: Staging }) {
  const counter = stagedCounter(staging)
  return (
    <>
      <span aria-hidden="true" className="text-muted-foreground/40">·</span>
      <span
        data-testid="commit-bottom-bar-staged-counter"
        className={cn('whitespace-nowrap tabular-nums', counter.tone)}
        title={counter.title}
      >
        {counter.label}
      </span>
    </>
  )
}

/** What the draft is doing, the staging count, and Hide. */
export function CommitHeader({ composer, staging, onHide }: ComposerProps & { onHide: () => void }) {
  const status = commitStatus(composer.suggest, composer.commit, composer.edited)
  return (
    <header className="flex shrink-0 items-center justify-between gap-2 border-b bg-muted/20 px-3 py-1.5">
      <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs">
        <span className="flex items-center gap-1.5 font-medium text-muted-foreground">
          <GitCommit className="h-3.5 w-3.5 shrink-0 self-center" />
          Commit
        </span>
        <span className={cn('whitespace-nowrap', status.tone)} data-testid="commit-bottom-bar-status">
          {status.label}
        </span>
        {staging.active && staging.stageable > 0 ? <StagedCounter staging={staging} /> : null}
      </div>
      <Button
        type="button"
        variant="ghost"
        size="sm"
        onClick={onHide}
        className="h-7 shrink-0 px-2 text-xs text-muted-foreground"
        data-testid="commit-bottom-bar-collapse"
      >
        Hide
      </Button>
    </header>
  )
}

function MessageField({ composer }: { composer: CommitComposer }) {
  const { generating, committing } = composer.gate
  return (
    <textarea
      data-testid="commit-bottom-bar-textarea"
      value={composer.draft}
      onChange={(e) => composer.edit(e.target.value)}
      disabled={generating || committing}
      placeholder={messagePlaceholder(generating, committing)}
      aria-label="Commit message"
      className={cn(
        'min-h-[6rem] w-full flex-1 resize-none overflow-y-auto rounded-md border border-input bg-background px-3 py-2',
        // 16px on a phone: iOS zooms the page into any field typed below it.
        'font-mono text-base leading-relaxed sm:text-xs',
        'placeholder:font-sans placeholder:text-muted-foreground',
        'focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring',
        'disabled:cursor-not-allowed disabled:opacity-50',
      )}
    />
  )
}

function ErrorStrip({ text }: { text: string }) {
  return (
    <div
      data-testid="commit-bottom-bar-error"
      className="rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2 text-xs text-destructive wrap-anywhere"
      role="alert"
    >
      <span className="mr-1 font-medium">Error:</span>
      {text}
    </div>
  )
}

function SignedBadge() {
  return (
    <span
      data-testid="commit-bottom-bar-signed-badge"
      className="inline-flex items-center gap-1 rounded-md border border-emerald-600/40 px-2 py-0.5 text-xs font-medium text-emerald-700 dark:text-emerald-400"
    >
      <ShieldCheck className="h-3.5 w-3.5" />
      Signed
    </span>
  )
}

function CommitActions({ composer }: { composer: CommitComposer }) {
  const { suggest, commit, gate } = composer
  return (
    <div className="flex flex-wrap items-center justify-end gap-2">
      <Button
        type="button"
        variant="outline"
        size="sm"
        data-testid="commit-bottom-bar-generate"
        onClick={composer.generate}
        disabled={gate.generating || gate.committing}
      >
        <Sparkles />
        {generateLabel(suggest)}
      </Button>
      <Button
        type="button"
        size="sm"
        data-testid="commit-bottom-bar-commit"
        onClick={composer.commitDraft}
        disabled={!canCommit(gate)}
        title={commitTitle(gate)}
      >
        <GitCommit />
        {gate.committing ? 'Committing…' : 'Commit'}
      </Button>
      {commit.isSuccess && commit.data?.signed ? <SignedBadge /> : null}
    </div>
  )
}

function CommitHint({ composer, staging }: ComposerProps) {
  if (composer.gate.message.length === 0 && !composer.gate.generating) {
    return (
      <p className="text-xs text-muted-foreground">
        The message is empty — type one, or generate it.
      </p>
    )
  }
  if (!staging.blocksCommit) return null
  return (
    <p data-testid="commit-bottom-bar-staging-hint" className="text-xs text-destructive">
      No files selected — tick at least one in the file list.
    </p>
  )
}

/**
 * The message fills the slot's remaining height, so dragging the resize handle above it in
 * FilesModePane trades that height directly with the file list.
 */
export function CommitComposerBody({ composer, staging }: ComposerProps) {
  const errorText = commitBarError(composer.commit, composer.suggest)
  return (
    <div className="flex-1 min-h-0 flex flex-col px-3 py-2 gap-2">
      <MessageField composer={composer} />
      {errorText ? <ErrorStrip text={errorText} /> : null}
      <CommitActions composer={composer} />
      <CommitHint composer={composer} staging={staging} />
    </div>
  )
}
