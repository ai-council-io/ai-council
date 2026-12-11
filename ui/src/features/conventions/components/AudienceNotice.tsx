import { Badge } from '@/components/ui/badge'
import { Tooltip, TooltipTrigger, TooltipContent } from '@/components/ui/tooltip'
import { ScanEye } from 'lucide-react'

/**
 * Who a rule is written for: `authoring`, `review`, or `both`.
 *
 * One rulebook, two readers. A rule addressed to whoever WRITES code ("read the
 * knowledge base before opening a file") is not something a reviewer can check
 * against a diff; a rule addressed to a REVIEWER spends an authoring turn's
 * channel budget every turn if it is delivered there. The axis separates the two
 * sets so neither crowds the other out.
 *
 * `authoring` is the default and carries NO badge — the same reasoning as
 * `project-wide`, which appears only when the scope is not the ordinary one. A
 * badge on every row is a badge nobody reads.
 *
 * The distinction matters here more than most, because it is otherwise
 * invisible: a review rule looks identical in this list to one that reaches the
 * agent every turn, and its absence from an author's context reads as a bug.
 */
export function AudienceBadge({ audience }: { audience: string }) {
  if (audience !== 'review' && audience !== 'both') return null
  const isReview = audience === 'review'
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Badge
          variant="secondary"
          className="gap-1 border-violet-500/30 bg-violet-500/10 text-violet-700 dark:text-violet-300"
        >
          <ScanEye className="h-3 w-3" />
          {isReview ? 'review only' : 'review + authoring'}
        </Badge>
      </TooltipTrigger>
      <TooltipContent>
        {isReview
          ? 'Reaches automatic code review. Agents writing code never see it.'
          : 'Reaches automatic code review and agents writing code.'}
      </TooltipContent>
    </Tooltip>
  )
}

/**
 * The same fact in the detail panel, where there is room to say what it costs.
 */
export function AudienceNotice({ audience }: { audience: string }) {
  if (audience !== 'review') return null
  return (
    <div className="rounded-md border border-violet-500/25 bg-violet-500/5 px-3 py-2 text-xs">
      <div className="flex items-center gap-1.5">
        <ScanEye className="h-3.5 w-3.5 shrink-0 text-violet-600 dark:text-violet-400" />
        <span className="font-medium text-foreground">
          Code review reads this rule; agents writing code do not
        </span>
      </div>
      <p className="mt-1 text-muted-foreground">
        It is checked when a change is reviewed against the project's rules, and
        it never arrives in an authoring turn — so it costs nothing from the
        budget those turns share. Switch the audience to “Authoring and review”
        if a writer should follow it too.
      </p>
    </div>
  )
}
