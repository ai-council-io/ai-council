import type { ReactNode } from 'react'
import { AlertTriangle, ChevronRight, GitCommitHorizontal } from 'lucide-react'
import { cn } from '@/lib/utils'
import type { FixCommit, FixCommitsVerdict } from '../lib/fix-commits'

/** How many characters of a sha the page shows — git's own short form. */
export const SHA_SHOWN = 7

const ICON = 'h-4 w-4 shrink-0'

type Tone = 'plain' | 'muted' | 'warn'

/**
 * Which commits on the page's branch say they fix an open defect (DF-7.5), as `list_defects` says it: computed from
 * git, never stored, and only a proposal — the person closes a defect with evidence. It stands beside the open count
 * as a short phrase; what was searched and why a commit is not evidence open beneath it. Nothing is printed while
 * the search runs, or when no defect is open and nothing was asked.
 */
export function FixCommitsLine({ verdict }: Readonly<{ verdict: FixCommitsVerdict }>) {
  if (verdict.state === 'reading' || verdict.state === 'nothing-open') return null
  if (verdict.state === 'unread') {
    return (
      <Disclosure tone="warn" icon={<AlertTriangle className={ICON} />} phrase="Fix commits not searched">
        Commits that fix these defects could not be searched ({verdict.cause}), so none is named here — not that
        none exists.
      </Disclosure>
    )
  }
  const n = verdict.commits.length
  return (
    <Disclosure
      tone={lineTone(n, verdict.searched)}
      icon={<GitCommitHorizontal className={n > 0 ? `${ICON} text-sky-600 dark:text-sky-400` : ICON} />}
      phrase={shortPhrase(n, verdict.searched)}
    >
      {n > 0 ? <Found commits={verdict.commits} /> : <NoneFound searched={verdict.searched} />}
      <Caveats verdict={verdict} />
    </Disclosure>
  )
}

function shortPhrase(found: number, searched: readonly string[]): string {
  if (found > 0) return found === 1 ? '1 commit says it fixes a defect' : `${found} commits say they fix a defect`
  return searched.length > 0 ? 'No fix commits on this branch' : 'No repository searched for fix commits'
}

/** A finding to read; nothing found where something was searched needs nothing; nothing searched is a warning. */
function lineTone(found: number, searched: readonly string[]): Tone {
  if (found > 0) return 'plain'
  return searched.length > 0 ? 'muted' : 'warn'
}

/** A short phrase on the count's line that opens to the whole sentence under it. */
function Disclosure({
  tone,
  icon,
  phrase,
  children,
}: Readonly<{ tone: Tone; icon: ReactNode; phrase: string; children: ReactNode }>) {
  return (
    <details data-testid="defects-fix-commits" className="group min-w-0 basis-full text-sm sm:basis-auto">
      <summary
        className={cn(
          'flex w-fit cursor-pointer list-none items-center gap-1.5 rounded-sm [&::-webkit-details-marker]:hidden',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
          tone === 'warn' && 'text-amber-700 dark:text-amber-400',
          tone === 'muted' && 'text-muted-foreground',
        )}
      >
        {icon}
        {phrase}
        <ChevronRight aria-hidden className="h-3.5 w-3.5 shrink-0 transition-transform group-open:rotate-90 motion-reduce:transition-none" />
      </summary>
      <p className="mt-1.5 max-w-prose text-xs leading-relaxed text-muted-foreground">{children}</p>
    </details>
  )
}

function Found({ commits }: Readonly<{ commits: FixCommit[] }>) {
  const n = commits.length
  return (
    <>
      {n} {n === 1 ? 'commit on this branch says it fixes' : 'commits on this branch say they fix'} an open
      defect, marked on {n === 1 ? 'its card' : 'their cards'}. A commit message is its author’s claim, not
      evidence: close a defect with what proves the fix — a test seen failing on the old code and passing on the
      new, or a live run.
    </>
  )
}

function NoneFound({ searched }: Readonly<{ searched: string[] }>) {
  if (searched.length === 0) {
    return <>No repository could be searched for commits that fix these defects, so none is named here.</>
  }
  return <>No commit on this branch says it fixes an open defect (searched {searched.join(', ')}).</>
}

type Read = Extract<FixCommitsVerdict, { state: 'read' }>

function Caveats({ verdict }: Readonly<{ verdict: Read }>) {
  return (
    <>
      {verdict.shallow.map((repo) => (
        <span key={`shallow-${repo}`}>
          {' '}
          AI Council’s copy of {repo} carries truncated history: an older fix commit is not seen.
        </span>
      ))}
      {verdict.notSearched.map((r) => (
        <span key={`unsearched-${r.repo}`}>
          {' '}
          {r.repo} was not searched: {r.reason}.
        </span>
      ))}
      {verdict.cut && <span> Only the first {verdict.commits.length} commits are listed.</span>}
    </>
  )
}

/** The mark on a defect's card: the newest commit that names it; every one of them in the tooltip. */
export function FixCommitMark({ commits }: Readonly<{ commits: readonly FixCommit[] }>) {
  const [first] = commits
  if (!first) return null
  const said = commits.map((c) => `${c.sha.slice(0, 12)} in ${c.repo}: “${c.subject}”`).join('\n')
  return (
    <span
      data-testid="defect-fix-commit"
      title={`${said}\nIts author says it fixes this defect. Close it with evidence of the fix.`}
      className="inline-flex shrink-0 items-center gap-1 text-sky-700 dark:text-sky-400"
    >
      <GitCommitHorizontal className="h-3.5 w-3.5 shrink-0" aria-hidden />
      <span className="font-mono">{first.sha.slice(0, SHA_SHOWN)}</span>
      {commits.length > 1 && <span className="tabular-nums">+{commits.length - 1}</span>}
      <span className="sr-only">a commit says it fixes this defect</span>
    </span>
  )
}
