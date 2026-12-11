import { GitCommitHorizontal } from 'lucide-react'
import type { CommitAtStart } from '@/types/api'
import { formatAbsoluteDate } from '@/lib/format-date'
import { cn } from '@/lib/utils'

const SHORT_SHA = 7

function shortSha(sha: string): string {
  return sha.slice(0, SHORT_SHA)
}

/** Every repository on its own line, for a tooltip: repo, full sha, date, subject. */
function describe(commits: CommitAtStart[]): string {
  return commits
    .map((c) => {
      const when = c.committed_at ? ` · ${formatAbsoluteDate(c.committed_at)}` : ''
      return `${c.repo}: ${c.sha}${when}\n${c.subject}`
    })
    .join('\n\n')
}

interface StartCommitsProps {
  /** `null`/absent: the job recorded none — older than the record, or stopped before the clone. */
  commits: CommitAtStart[] | null | undefined
  /** A running job that has not recorded its commits has not reached that step YET. */
  running: boolean
  /** One line for a history row: the first repository and how many more. */
  compact?: boolean
}

/**
 * The commit each repository stood on as an analysis run started (ADR-203).
 *
 * A missing record is said in words — "not recorded" — never shown as an empty space, which would
 * read as "no repositories". One repository's name is left out: it would only repeat the project.
 */
export function StartCommits({ commits, running, compact = false }: Readonly<StartCommitsProps>) {
  if (!commits || commits.length === 0) {
    const missing = running ? 'Commit not recorded yet' : 'Commit not recorded'
    return (
      <span className="text-xs text-muted-foreground">
        {compact ? (running ? 'not yet' : 'not recorded') : missing}
      </span>
    )
  }

  if (compact) {
    const [first, ...rest] = commits
    return (
      <span className="flex min-w-0 items-center gap-1.5" title={describe(commits)}>
        <code className="shrink-0 font-mono text-xs">{shortSha(first.sha)}</code>
        <span className="min-w-0 truncate text-xs text-muted-foreground">{first.subject}</span>
        {rest.length > 0 && (
          <span className="shrink-0 text-xs tabular-nums text-muted-foreground">+{rest.length}</span>
        )}
      </span>
    )
  }

  const several = commits.length > 1
  return (
    <ul className="space-y-1" aria-label="Commits the run started from">
      {commits.map((c) => (
        <li
          key={c.repo}
          className="flex min-w-0 items-center gap-2 text-sm"
          title={describe([c])}
        >
          <GitCommitHorizontal className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
          {several && <span className="shrink-0 font-medium">{c.repo}</span>}
          <code className="shrink-0 rounded bg-muted px-1 py-0.5 font-mono text-xs">
            {shortSha(c.sha)}
          </code>
          <span className={cn('min-w-0 truncate', several && 'text-muted-foreground')}>
            {c.subject}
          </span>
        </li>
      ))}
    </ul>
  )
}
