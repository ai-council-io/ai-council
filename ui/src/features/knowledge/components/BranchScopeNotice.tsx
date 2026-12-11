import { GitBranch, GitCommitHorizontal } from 'lucide-react'
import { cn } from '@/lib/utils'

interface BranchScope {
  /** Entries this filter matches that the reader's branch scope hides. */
  total?: number
  /** Which branches hold them — capped by the server at three. */
  branches?: string[]
  /** How many branches hold them in total, named or not. */
  branches_total?: number
}

interface BranchScopeNoticeProps {
  scope?: BranchScope
  /**
   * Why part of the view is read whole rather than as of the branch's fork (ADR-233): the server's own
   * reason, empty when every line was cut or none needed to be.
   */
  cutoffUnknown?: string
  /** Switch the page's branch filter. The picker is the same control. */
  onPick: (branch: string) => void
}

/**
 * Tells the reader that the list they are holding is a VIEW, not the base (AF-346).
 *
 * ## What it does not do
 *
 * It cannot derive the reader's branch and show it automatically, the way a knowledge
 * WRITE now does. A write is attributed to a session whose working tree was measured by
 * the hook; a UI read carries no such measurement, so the honest move is to say which
 * view this is rather than to guess which one was wanted.
 *
 * ## Why a sentence and not a number
 *
 * The count already existed — the server has always answered `out_of_scope`, and the MCP
 * surface renders it as a sentence. The UI declared neither, so a reader here saw a list,
 * a total, and nothing to suggest either was partial. That is the same failure this
 * project fixed for conventions on 2026-08-25: a bare marker beside real content reads as
 * completeness, because nothing on screen contradicts it.
 *
 * The wording deliberately matches `_out_of_scope_hint` in the MCP tool. One idea, one
 * phrasing, two surfaces — two phrasings of one idea drift, and the drift is invisible
 * because each reads correctly on its own. The same holds for `cutoffUnknown` and `_cutoff_unknown`.
 *
 * The two accounts are independent: a view can hide entries of other branches and still be read whole
 * on a line whose fork was never recorded, so each has its own line and neither waits for the other.
 */
export function BranchScopeNotice({ scope, cutoffUnknown, onPick }: BranchScopeNoticeProps) {
  return (
    <>
      <HiddenEntries scope={scope} onPick={onPick} />
      <ReadWhole reason={cutoffUnknown} />
    </>
  )
}

const NOTICE =
  'flex flex-wrap items-center gap-x-2 gap-y-1 rounded-md border border-border/60 bg-muted/40 px-3 py-2 text-xs text-muted-foreground'

function ReadWhole({ reason }: { reason?: string }) {
  if (!reason) return null
  // The server's reason names merges and commits and runs to several lines; open, it alone would take the
  // list's window on a short phone, so the sentence stands and the reason waits behind "Why".
  return (
    <div className={cn(NOTICE, 'flex-nowrap items-start')} role="status">
      <GitCommitHorizontal className="mt-px h-3.5 w-3.5 shrink-0" />
      <details className="min-w-0">
        <summary className="cursor-pointer list-none [&::-webkit-details-marker]:hidden">
          Part of this view is <span className="text-foreground">read whole</span>, so it may show knowledge
          written after the branch was cut. <span className="text-foreground underline">Why</span>
        </summary>
        <p className="mt-1 break-words">{reason}</p>
      </details>
    </div>
  )
}

function HiddenEntries({ scope, onPick }: Omit<BranchScopeNoticeProps, 'cutoffUnknown'>) {
  const hidden = scope?.total ?? 0
  if (!hidden) return null

  const named = (scope?.branches ?? []).filter(Boolean)
  const every = scope?.branches_total ?? named.length
  const unnamed = every > named.length ? every - named.length : 0
  const one = hidden === 1

  return (
    <div className={NOTICE} role="status">
      <GitBranch className="h-3.5 w-3.5 shrink-0" />
      <span>
        You are reading the <span className="text-foreground">default-branch view</span>.{' '}
        <span className="text-foreground">
          {hidden} {one ? 'entry' : 'entries'}
        </span>{' '}
        {one ? 'matches' : 'match'} these filters
        {named.length === 0 && ' on other branches'} and {one ? 'is' : 'are'} not listed.
      </span>
      <BranchButtons names={named} onPick={onPick} />
      {unnamed > 0 && <span>and {unnamed} more</span>}
    </div>
  )
}

function BranchButtons({ names, onPick }: { names: string[]; onPick: (branch: string) => void }) {
  return names.map((name) => (
    <button
      key={name}
      type="button"
      onClick={() => onPick(name)}
      className="rounded border border-border/60 px-1.5 py-0.5 font-mono text-[11px] text-foreground transition-colors hover:bg-accent hover:text-accent-foreground"
    >
      {name}
    </button>
  ))
}
