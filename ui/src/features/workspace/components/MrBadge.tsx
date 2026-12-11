import { ExternalLink, GitMerge, GitPullRequest, GitPullRequestClosed } from 'lucide-react'
import { cn } from '@/lib/utils'
import { MR_TONE, mrState, type MrState } from '../lib/mr-visual'


const ICON: Record<MrState, typeof GitPullRequest> = {
  open: GitPullRequest,
  merged: GitMerge,
  closed: GitPullRequestClosed,
  unknown: GitPullRequest,
}


/**
 * One merge request: its forge-side identity and state, linking to the forge.
 *
 * It renders as its own anchor, so a caller must place it OUTSIDE any link —
 * nested `<a>` is invalid HTML. The label truncates inside the width it is
 * given (`max-w-full`), so a long repository name cannot push the badge past
 * the list that draws it.
 */
export function MrBadge({
  label,
  state: rawState,
  targetBranch,
  url,
  testId,
}: {
  label: string
  state: string
  targetBranch?: string
  url?: string
  testId: string
}) {
  const state = mrState(rawState)
  const Icon = ICON[state]
  const tooltipParts = [label, rawState || 'unknown state']
  if (targetBranch) tooltipParts.push(`→ ${targetBranch}`)
  const tooltip = tooltipParts.join(' · ')
  const className = cn(
    'inline-flex max-w-full min-w-0 items-center gap-1 rounded-md border px-1.5 py-0.5 text-[11px] font-medium',
    MR_TONE[state],
  )
  const body = (
    <>
      <Icon aria-hidden="true" className="h-3 w-3 shrink-0" />
      <span className="min-w-0 truncate">{label}</span>
    </>
  )
  if (!url) {
    return (
      <span data-testid={testId} data-state={state} title={tooltip} className={className}>
        {body}
      </span>
    )
  }
  return (
    <a
      data-testid={testId}
      data-state={state}
      href={url}
      target="_blank"
      rel="noreferrer noopener"
      title={`${tooltip} — opens in new tab`}
      onClick={(e) => e.stopPropagation()}
      className={cn(className, 'transition-colors hover:bg-muted')}
    >
      {body}
      <ExternalLink aria-hidden="true" className="h-3 w-3 shrink-0 opacity-60" />
    </a>
  )
}
