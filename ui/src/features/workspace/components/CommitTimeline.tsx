import type { ReactNode } from 'react'
import { useState } from 'react'
import { ChevronRight, FileText } from 'lucide-react'
import type { TaskCommit } from '@/types/api'
import { formatRelative } from '../lib/format-relative'
import { cn } from '@/lib/utils'

// --------------------------------------------------------------------------- #
// CommitTimeline — the local commits on a task branch, newest first.          #
//                                                                             #
// Design notes, because two of them are decisions rather than styling:        #
//                                                                             #
//   • Rows are NOT numbered. Every other station in this panel carries a      #
//     `· 03 /` ordinal because it is a step in a sequence; a commit already   #
//     HAS an identity, and it is the sha. Numbering it would invent a second  #
//     one that disagrees with git the moment history is rewritten.            #
//                                                                             #
//   • The carrying signal is pushed-ness, not recency. `⇡` (sky — the same    #
//     accent the push station uses) means the commit is still local; `✓`      #
//     (muted) means the remote already has it. Two tones, one question:       #
//     "what would Push send?"                                                 #
//                                                                             #
//   • A commit whose file list the agent truncated says so on its own row.    #
//     A list that looks whole is how a reviewer approves what they were never #
//     shown.                                                                  #
// --------------------------------------------------------------------------- #


export interface CommitTimelineProps {
  commits: TaskCommit[]
  /** Commits beyond the agent's cap that were not listed. */
  commitsOmitted?: number
  /** Sha of the commit whose diff is currently on the right. */
  selectedSha?: string
  /** Path selected within that commit, if any. */
  selectedPath?: string
  /** Open one commit's own diff. `path` is empty for "the whole commit". */
  onSelectCommitFile?: (sha: string, path: string) => void
  /** Replaces the default "no local commits" card — the parent knows whether
   *  the list is empty because nothing was committed or because the diff could
   *  not be fetched, and those must not render identically. */
  emptyState?: ReactNode
}


export function CommitTimeline({
  commits,
  commitsOmitted = 0,
  selectedSha,
  selectedPath,
  onSelectCommitFile,
  emptyState,
}: CommitTimelineProps) {
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(
    // The newest commit opens by default: coming back to a task, "what did I
    // just land" is the question, and it costs one row of height to answer.
    () => new Set(commits.length > 0 ? [commits[0]!.sha] : []),
  )

  const unpushed = commits.filter((c) => !c.pushed).length

  return (
    <div
      data-testid="commit-timeline"
      className="h-full flex flex-col bg-background overflow-hidden"
    >
      <div className="flex shrink-0 items-baseline gap-2 border-b bg-muted/20 px-3 py-2 text-xs">
        <span className="font-medium text-muted-foreground">Commits</span>
        <span className="tabular-nums text-muted-foreground">
          {commits.length} local
        </span>
        {unpushed > 0 ? (
          <>
            <span aria-hidden="true" className="text-muted-foreground/40">·</span>
            <span
              data-testid="commit-timeline-unpushed"
              className="tabular-nums text-sky-700 dark:text-sky-400"
            >
              {unpushed} unpushed
            </span>
          </>
        ) : null}
      </div>

      <div className="flex-1 min-h-0 overflow-y-auto">
        {commits.length === 0 ? (
          emptyState ?? <NoLocalCommits />
        ) : (
          <ul className="divide-y">
            {commits.map((c) => (
              <CommitRow
                key={c.sha}
                commit={c}
                open={expanded.has(c.sha)}
                onToggle={() => {
                  setExpanded((prev) => {
                    const next = new Set(prev)
                    if (next.has(c.sha)) next.delete(c.sha)
                    else next.add(c.sha)
                    return next
                  })
                }}
                isSelected={selectedSha === c.sha}
                selectedPath={selectedPath}
                onSelectCommitFile={onSelectCommitFile}
              />
            ))}
          </ul>
        )}

        {commitsOmitted > 0 ? (
          <p
            data-testid="commit-timeline-omitted"
            className="px-3 py-2 text-xs text-amber-800 dark:text-amber-300"
          >
            {commitsOmitted} older{' '}
            {commitsOmitted === 1 ? 'commit is' : 'commits are'} not listed; this
            timeline is partial
          </p>
        ) : null}
      </div>
    </div>
  )
}


function NoLocalCommits() {
  return (
    <div className="p-4">
      <p className="text-sm font-medium">No local commits</p>
      <p className="mt-1 text-sm text-muted-foreground">
        Nothing has been committed on this branch since the task was created.
      </p>
    </div>
  )
}


function CommitRow({
  commit,
  open,
  onToggle,
  isSelected,
  selectedPath,
  onSelectCommitFile,
}: {
  commit: TaskCommit
  open: boolean
  onToggle: () => void
  isSelected: boolean
  selectedPath?: string
  onSelectCommitFile?: (sha: string, path: string) => void
}) {
  const short = commit.sha.slice(0, 7)
  return (
    <li data-testid={`commit-row-${short}`} data-selected={isSelected}>
      <div
        className={cn(
          'flex items-start gap-2 px-2 py-1.5 group',
          isSelected && 'bg-foreground/[0.04]',
        )}
      >
        <button
          type="button"
          aria-label={open ? 'Collapse files' : 'Expand files'}
          data-testid={`commit-expand-${short}`}
          onClick={onToggle}
          className="mt-0.5 shrink-0 text-muted-foreground/60 hover:text-foreground transition-colors"
        >
          <ChevronRight
            className={cn('h-3 w-3 transition-transform', open && 'rotate-90')}
          />
        </button>

        <span
          data-testid={`commit-pushed-${short}`}
          data-pushed={commit.pushed}
          title={
            commit.pushed
              ? 'Already on the remote'
              : 'Not on the remote — Push would send this'
          }
          className={cn(
            'mt-0.5 shrink-0 text-xs leading-none',
            commit.pushed
              ? 'text-muted-foreground/50'
              : 'text-sky-700 dark:text-sky-400',
          )}
        >
          {commit.pushed ? '✓' : '⇡'}
        </span>

        <button
          type="button"
          data-testid={`commit-open-${short}`}
          onClick={() => onSelectCommitFile?.(commit.sha, '')}
          className="flex-1 min-w-0 text-left"
          title="Show this commit's own diff"
        >
          <span className="flex items-baseline gap-2 min-w-0">
            <span className="shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground">
              {short}
            </span>
            <span className="text-xs text-foreground/90 truncate group-hover:text-foreground">
              {commit.subject || '(no subject)'}
            </span>
          </span>
          <span className="flex items-baseline gap-2 mt-0.5 min-w-0">
            <span className="truncate text-[11px] text-muted-foreground">
              {commit.author_name || 'unknown'} ·{' '}
              {formatRelative(commit.committed_at_unix)}
              {commit.repo ? ` · ${commit.repo}` : ''}
            </span>
          </span>
        </button>

        <span className="mt-0.5 shrink-0 font-mono text-[11px] tabular-nums">
          <span className="text-emerald-700 dark:text-emerald-400">
            +{commit.lines_added}
          </span>{' '}
          <span className="text-destructive">−{commit.lines_removed}</span>
        </span>
      </div>

      {open ? (
        <ul className="pl-8 pr-2 pb-1.5">
          {commit.files.length === 0 ? (
            <li className="py-0.5 text-xs text-muted-foreground">
              No files recorded for this commit
            </li>
          ) : (
            commit.files.map((f) => {
              const active = isSelected && selectedPath === f.path
              return (
                <li key={f.path}>
                  <button
                    type="button"
                    data-testid={`commit-file-${short}-${f.path}`}
                    data-selected={active}
                    onClick={() => onSelectCommitFile?.(commit.sha, f.path)}
                    className={cn(
                      'flex w-full min-w-0 items-baseline gap-2 rounded-md px-1 py-0.5 text-left',
                      'transition-colors hover:bg-muted/60',
                      active && 'bg-muted',
                    )}
                    title={`Show ${f.path} as it changed in ${short}`}
                  >
                    <FileText className="h-3 w-3 shrink-0 text-muted-foreground/50 self-center" />
                    <span className="min-w-0 truncate font-mono text-[11px] text-foreground/80">
                      {f.path}
                    </span>
                    <span className="ml-auto shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground">
                      +{f.lines_added} −{f.lines_removed}
                    </span>
                  </button>
                </li>
              )
            })
          )}
          {commit.files_omitted > 0 ? (
            <li
              data-testid={`commit-files-omitted-${short}`}
              className="py-0.5 text-xs text-amber-800 dark:text-amber-300"
            >
              {commit.files_omitted} more{' '}
              {commit.files_omitted === 1 ? 'file' : 'files'} in this commit are
              not listed
            </li>
          ) : null}
        </ul>
      ) : null}
    </li>
  )
}


export default CommitTimeline
